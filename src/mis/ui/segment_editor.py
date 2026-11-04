"""Revisión y corrección básica de segmentos (original y traducción en paralelo)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
    QPlainTextEdit,
)

from mis.core import languages
from mis.jobs import documents as docs
from mis.jobs.model import Job
from mis.subtitles.formats import format_timestamp, parse_timestamp
from mis.subtitles.model import Segment, SubtitleDocument
from mis.ui.theme import C, mono_font

COL_START, COL_END, COL_ORIG, COL_TR, COL_FLAGS = range(5)


class _MultilineDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        if index.column() in (COL_ORIG, COL_TR):
            ed = QPlainTextEdit(parent)
            ed.setTabChangesFocus(True)
            return ed
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index):
        if isinstance(editor, QPlainTextEdit):
            editor.setPlainText(index.data(Qt.ItemDataRole.EditRole) or "")
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        if isinstance(editor, QPlainTextEdit):
            model.setData(index, editor.toPlainText().strip(), Qt.ItemDataRole.EditRole)
        else:
            super().setModelData(editor, model, index)


class SegmentEditor(QWidget):
    saved = Signal()
    regenerate_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.job: Job | None = None
        self.orig: SubtitleDocument | None = None
        self.trans: SubtitleDocument | None = None
        self._dirty_orig = False
        self._dirty_tr = False
        self._loading = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Comparar con"))
        self.lang = QComboBox()
        self.lang.setMinimumWidth(160)
        self.lang.currentIndexChanged.connect(self._load_translation)
        bar.addWidget(self.lang)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar en el texto")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        bar.addWidget(self.search, 1)
        self.only_flagged = QCheckBox("Solo marcados para revisar")
        self.only_flagged.toggled.connect(self._filter)
        bar.addWidget(self.only_flagged)
        lay.addLayout(bar)

        self.model = QStandardItemModel(0, 5)
        self.model.setHorizontalHeaderLabels(["Inicio", "Fin", "Original", "Traducción", "Avisos"])
        self.model.itemChanged.connect(self._changed)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegate(_MultilineDelegate(self.table))
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_START, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_END, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_ORIG, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_TR, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_FLAGS, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.table, 1)

        foot = QHBoxLayout()
        self.info = QLabel()
        self.info.setObjectName("Muted")
        self.info.setWordWrap(True)
        foot.addWidget(self.info, 1)
        self.discard_btn = QPushButton("Descartar correcciones")
        self.discard_btn.setProperty("kind", "flat")
        self.discard_btn.clicked.connect(self._discard)
        self.save_btn = QPushButton("Guardar correcciones")
        self.save_btn.clicked.connect(self.save)
        self.regen_btn = QPushButton("Regenerar archivos")
        self.regen_btn.setProperty("kind", "primary")
        self.regen_btn.setToolTip("Vuelve a crear SRT, VTT, TXT y vídeos con las correcciones, reutilizando lo ya procesado.")
        self.regen_btn.clicked.connect(self._regenerate)
        foot.addWidget(self.discard_btn)
        foot.addWidget(self.save_btn)
        foot.addWidget(self.regen_btn)
        lay.addLayout(foot)
        self._update_buttons()

    # ------------------------------------------------------------------
    def has_unsaved(self) -> bool:
        return self._dirty_orig or self._dirty_tr

    def set_job(self, job: Job | None, force: bool = False) -> None:
        same = self.job is not None and job is not None and self.job.id == job.id
        if same and not force and self.has_unsaved():
            self.job = job
            return
        self.job = job
        self._loading = True
        current_lang = self.lang.currentData() if same else None
        self.lang.blockSignals(True)
        self.lang.clear()
        self.lang.addItem("Sin traducción", "")
        if job:
            for code in docs.available_translations(job):
                mark = " (corregida)" if docs.has_translation_edits(job, code) else ""
                self.lang.addItem(languages.name(code) + mark, code)
        idx = self.lang.findData(current_lang) if current_lang else (1 if self.lang.count() > 1 else 0)
        self.lang.setCurrentIndex(max(0, idx))
        self.lang.blockSignals(False)
        self.orig = docs.load_transcript(job) if job else None
        self._loading = False
        self._load_translation()

    def _load_translation(self) -> None:
        job = self.job
        code = self.lang.currentData()
        self.trans = docs.load_translation(job, code) if (job and code) else None
        self._fill()

    def _fill(self) -> None:
        self._loading = True
        self.model.removeRows(0, self.model.rowCount())
        mono = mono_font(9)
        segs = self.orig.segments if self.orig else []
        tsegs = self.trans.segments if self.trans and len(self.trans.segments) == len(segs) else None
        for i, s in enumerate(segs):
            row = []
            for t in (s.start, s.end):
                it = QStandardItem(format_timestamp(t))
                it.setFont(mono)
                it.setForeground(QColor(C["muted"]))
                row.append(it)
            row.append(QStandardItem(s.text))
            tr_item = QStandardItem(tsegs[i].text if tsegs else "")
            tr_item.setEditable(tsegs is not None)
            row.append(tr_item)
            flags = tsegs[i].flags if tsegs else []
            fl = QStandardItem(", ".join(flags))
            fl.setEditable(False)
            if flags:
                fl.setForeground(QColor(C["error"]))
                tr_item.setBackground(QColor(C["signal_soft"]))
            row.append(fl)
            self.model.appendRow(row)
        self.table.setColumnHidden(COL_TR, tsegs is None)
        self.table.setColumnHidden(COL_FLAGS, tsegs is None)
        self.table.resizeRowsToContents()
        self._dirty_orig = self._dirty_tr = False
        self._loading = False
        self._filter()
        self._update_info()
        self._update_buttons()

    def append_live(self, start: float, end: float, text: str) -> None:
        """Muestra segmentos que llegan mientras Whisper trabaja (solo lectura)."""
        if self.orig is not None:
            return
        mono = mono_font(9)
        row = []
        for t in (start, end):
            it = QStandardItem(format_timestamp(t))
            it.setFont(mono)
            it.setEditable(False)
            row.append(it)
        txt = QStandardItem(text)
        txt.setEditable(False)
        row += [txt, QStandardItem(""), QStandardItem("")]
        self._loading = True
        self.model.appendRow(row)
        self._loading = False
        self.table.setColumnHidden(COL_TR, True)
        self.table.setColumnHidden(COL_FLAGS, True)
        self.table.scrollToBottom()
        self.info.setText(f"Transcribiendo… {self.model.rowCount()} segmentos recibidos. Podrás corregirlos al terminar.")

    def _changed(self, item: QStandardItem) -> None:
        if self._loading:
            return
        if item.column() == COL_TR:
            self._dirty_tr = True
        else:
            self._dirty_orig = True
        self._update_buttons()

    def _filter(self) -> None:
        q = self.search.text().strip().lower()
        only = self.only_flagged.isChecked()
        for r in range(self.model.rowCount()):
            texts = " ".join((self.model.item(r, c).text() or "") for c in (COL_ORIG, COL_TR)).lower()
            flagged = bool(self.model.item(r, COL_FLAGS).text())
            self.table.setRowHidden(r, bool((q and q not in texts) or (only and not flagged)))

    def _update_info(self) -> None:
        if not self.job or not self.orig:
            self.info.setText("La transcripción aparecerá aquí cuando el trabajo la genere.")
            return
        n = len(self.orig.segments)
        parts = [f"{n} segmentos · idioma original {languages.name(self.orig.language)}"]
        if docs.has_transcript_edits(self.job):
            parts.append("transcripción corregida")
        if self.trans:
            flagged = sum(1 for s in self.trans.segments if s.flags)
            if flagged:
                parts.append(f"{flagged} traducciones marcadas para revisar")
        self.info.setText(" · ".join(parts) + ". Doble clic para corregir.")

    def _update_buttons(self) -> None:
        dirty = self.has_unsaved()
        self.save_btn.setEnabled(dirty)
        has_edits = bool(self.job and (docs.has_transcript_edits(self.job) or
                                       (self.lang.currentData() and docs.has_translation_edits(self.job, self.lang.currentData()))))
        self.discard_btn.setVisible(has_edits and not dirty)
        self.regen_btn.setEnabled(bool(self.orig) and not dirty)

    # ------------------------------------------------------------------
    def _collect(self) -> tuple[list[Segment], list[str]]:
        segs: list[Segment] = []
        tr_texts: list[str] = []
        for r in range(self.model.rowCount()):
            start = parse_timestamp(self.model.item(r, COL_START).text())
            end = parse_timestamp(self.model.item(r, COL_END).text())
            if end <= start:
                raise ValueError(f"Fila {r + 1}: el final debe ser posterior al inicio.")
            segs.append(Segment(start, end, self.model.item(r, COL_ORIG).text().strip()))
            tr_texts.append(self.model.item(r, COL_TR).text().strip())
        return segs, tr_texts

    def save(self) -> bool:
        if not self.job or not self.orig:
            return False
        try:
            segs, tr_texts = self._collect()
        except ValueError as exc:
            QMessageBox.warning(self, "Tiempo no válido", f"{exc}\nFormato esperado: 00:01:23,456")
            return False
        if self._dirty_orig:
            if self.trans is not None or docs.available_translations(self.job):
                ok = QMessageBox.question(
                    self, "Corregir el original",
                    "Has cambiado la transcripción original. Al regenerar, las traducciones se volverán a calcular "
                    "a partir del texto corregido (las correcciones de traducción actuales se conservarán aparte).\n\n¿Guardar?",
                )
                if ok != QMessageBox.StandardButton.Yes:
                    return False
            doc = SubtitleDocument(segs, self.orig.language, dict(self.orig.meta))
            docs.save_transcript_edits(self.job, doc)
        if self._dirty_tr and self.trans is not None:
            code = self.lang.currentData()
            tsegs = [Segment(s.start, s.end, t, []) for s, t in zip(segs, tr_texts)]
            docs.save_translation_edits(self.job, code, SubtitleDocument(tsegs, code, dict(self.trans.meta)))
        self.set_job(self.job, force=True)
        self.saved.emit()
        return True

    def _discard(self) -> None:
        if not self.job:
            return
        ok = QMessageBox.question(
            self, "Descartar correcciones",
            "Se volverá a usar el resultado automático. Tus correcciones no se borran: se guardan como copia (.bak) "
            "en la carpeta del trabajo.\n\n¿Continuar?",
        )
        if ok != QMessageBox.StandardButton.Yes:
            return
        code = self.lang.currentData()
        if code and docs.has_translation_edits(self.job, code):
            docs.discard_translation_edits(self.job, code)
        elif docs.has_transcript_edits(self.job):
            docs.discard_transcript_edits(self.job)
        self.set_job(self.job, force=True)
        self.saved.emit()

    def _regenerate(self) -> None:
        if self.has_unsaved() and not self.save():
            return
        self.regenerate_requested.emit()
