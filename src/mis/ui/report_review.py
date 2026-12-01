"""Pestaña «Informe»: revisar capturas y textos antes de crear los documentos.

- Capturas: marcar o desmarcar cuáles salen en el informe. Quitar una solo
  vuelve a maquetar; añadir una que la IA descartó, o un fotograma tomado a
  mano desde el editor, requiere volver a analizar (se avisa).
- Textos: título, resumen ejecutivo, apartados y puntos. Se guardan aparte
  (``report.edited.json``) y nunca sobrescriben el análisis automático.
"""

from __future__ import annotations
from mis.i18n import tr

import json
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mis.analysis.summary import Point, Report, Section, Step
from mis.analysis.vision import KIND_LABELS
from mis.engines import scenes
from mis.jobs import analysis_stages as an
from mis.jobs.model import Job
from mis.subtitles.formats import format_clock
from mis.ui.layout import flow_row, scrollable

POINT_TYPES = ("cita", "paráfrasis", "observación", "inferencia")


class _PointsTable(QTableWidget):
    """Puntos o pasos de un apartado: minuto (fijo), tipo y texto editables; Supr borra."""

    def __init__(self, rows: list, steps: bool, offset: float) -> None:
        super().__init__(0, 3 if not steps else 2)
        self.steps = steps
        self._items = list(rows)
        self.setHorizontalHeaderLabels([tr("Minuto"), tr("Tipo"), tr("Texto")] if not steps else [tr("Minuto"), tr("Paso")])
        self.verticalHeader().setVisible(False)
        self.setWordWrap(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        h = self.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        if not steps:
            h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(self.columnCount() - 1, QHeaderView.ResizeMode.Stretch)
        for it in rows:
            r = self.rowCount()
            self.insertRow(r)
            t = QTableWidgetItem("" if it.time is None else format_clock(it.time + offset))
            t.setFlags(t.flags() & ~Qt.ItemFlag.ItemIsEditable)
            t.setData(Qt.ItemDataRole.UserRole, it)
            self.setItem(r, 0, t)
            if not steps:
                self.setItem(r, 1, QTableWidgetItem(it.type))
            self.setItem(r, self.columnCount() - 1, QTableWidgetItem(it.text))
        self.resizeRowsToContents()
        self.setMinimumHeight(min(320, 34 + sum(self.rowHeight(r) for r in range(self.rowCount()))))
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Delete,) and self.state() != QAbstractItemView.State.EditingState:
            for r in sorted({i.row() for i in self.selectedIndexes()}, reverse=True):
                self.removeRow(r)
            return
        super().keyPressEvent(e)

    def values(self) -> list:
        out = []
        for r in range(self.rowCount()):
            orig = self.item(r, 0).data(Qt.ItemDataRole.UserRole)
            text = (self.item(r, self.columnCount() - 1).text() or "").strip()
            if not text:
                continue
            if self.steps:
                changed = text != orig.text
                out.append(Step(text, orig.time, orig.capture, [] if changed else list(orig.flags)))
            else:
                typ = (self.item(r, 1).text() or orig.type).strip().lower()
                if typ not in POINT_TYPES:
                    typ = orig.type
                changed = text != orig.text or typ != orig.type
                out.append(Point(text, typ, orig.time, [] if changed else list(orig.flags)))
        return out


class _SectionEditor(QFrame):
    def __init__(self, sec: Section, offset: float) -> None:
        super().__init__()
        self.sec = sec
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        span = f"{format_clock(sec.start + offset)}–{format_clock(sec.end + offset)}"
        head = QLabel(tr("Apartado · {span}", span = span))
        head.setObjectName("Faint")
        lay.addWidget(head)
        self.heading = QLineEdit(sec.heading)
        self.heading.setPlaceholderText(tr("Título del apartado"))
        lay.addWidget(self.heading)
        self.summary = QPlainTextEdit(sec.summary)
        self.summary.setPlaceholderText(tr("Resumen del apartado"))
        self.summary.setFixedHeight(76)
        lay.addWidget(self.summary)
        self.points = _PointsTable(sec.points, False, offset) if sec.points else None
        if self.points:
            lay.addWidget(self.points)
        self.steps = _PointsTable(sec.steps, True, offset) if sec.steps else None
        if self.steps:
            lay.addWidget(QLabel(tr("Pasos")))
            lay.addWidget(self.steps)

    def value(self) -> Section:
        s = self.sec
        return Section(
            heading=self.heading.text().strip() or s.heading, start=s.start, end=s.end,
            summary=self.summary.toPlainText().strip(),
            points=self.points.values() if self.points else [],
            steps=self.steps.values() if self.steps else [],
            captures=list(s.captures), warnings=list(s.warnings),
        )


class ReportReview(QWidget):
    apply_requested = Signal()  # «Actualizar documentos»

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.job: Job | None = None
        self._report: Report | None = None
        self._section_editors: list[_SectionEditor] = []
        self._dirty_texts = False
        self._loading = False
        self._base_key: str | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 10)
        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        self.apply_btn = QPushButton(tr("Actualizar documentos"))
        self.apply_btn.setProperty("kind", "primary")
        self.apply_btn.clicked.connect(self._apply)
        self.save_btn = QPushButton(tr("Guardar textos"))
        self.save_btn.clicked.connect(self.save_texts)
        self.discard_btn = QPushButton(tr("Volver al texto automático"))
        self.discard_btn.clicked.connect(self._discard)
        root.addWidget(flow_row(self.apply_btn, self.save_btn, self.discard_btn, hspacing=8))
        root.addWidget(self.status)

        self.inner = QTabWidget()
        self.inner.setDocumentMode(True)
        # Capturas
        cw = QWidget()
        cl = QVBoxLayout(cw)
        cl.setContentsMargins(0, 8, 0, 0)
        hint = QLabel(tr("Marca las que deben salir. Para añadir otra, ve al Editor, pausa en el momento "
                      "y pulsa «Capturar fotograma»."))
        hint.setObjectName("Faint")
        hint.setWordWrap(True)
        cl.addWidget(hint)
        self.caps = QListWidget()
        self.caps.setViewMode(QListView.ViewMode.IconMode)
        self.caps.setIconSize(QSize(176, 99))
        self.caps.setResizeMode(QListView.ResizeMode.Adjust)
        self.caps.setMovement(QListView.Movement.Static)
        self.caps.setSpacing(6)
        self.caps.setWordWrap(True)
        self.caps.setUniformItemSizes(True)
        self.caps.setGridSize(QSize(196, 150))
        self.caps.itemChanged.connect(self._cap_toggled)
        self.caps.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.caps.customContextMenuRequested.connect(self._cap_menu)
        cl.addWidget(self.caps, 1)
        self.empty_caps = QLabel(tr("Este trabajo no tiene capturas. Actívalas con «Opciones… › Informe con capturas»."))
        self.empty_caps.setObjectName("Muted")
        self.empty_caps.setWordWrap(True)
        cl.addWidget(self.empty_caps)
        self.inner.addTab(cw, tr("Capturas"))

        # Textos
        tw = QWidget()
        self.texts_layout = QVBoxLayout(tw)
        self.texts_layout.setContentsMargins(0, 8, 12, 8)
        self.texts_scroll = scrollable(tw)
        self.inner.addTab(self.texts_scroll, tr("Textos"))
        root.addWidget(self.inner, 1)

    # ------------------------------------------------------------------
    @property
    def captures_dir(self) -> Path:
        assert self.job is not None
        return self.job.work_dir / "captures"

    def set_job(self, job: Job | None, force: bool = False) -> None:
        if job is not None and self.job is not None and job.id == self.job.id and not force:
            self.job = job
            self._refresh_status()
            return
        if self._dirty_texts and self.job is not None:
            self.save_texts(quiet=True)
        self.job = job
        self.reload()

    def reload(self) -> None:
        self._loading = True
        try:
            self._load_captures()
            self._load_texts()
        finally:
            self._loading = False
        self._refresh_status()

    # --- capturas ---------------------------------------------------------
    def _descriptions(self) -> dict[str, dict]:
        out = {}
        d = self.captures_dir / "analysis"
        if d.is_dir():
            for f in d.glob("*.json"):
                try:
                    out[f.stem] = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
        return out

    def _capture_set(self) -> scenes.CaptureSet | None:
        if self.job is None or not any((self.captures_dir / n).exists() for n in ("captures.json", "selection.json")):
            return None
        return scenes.CaptureSet.load(self.captures_dir)

    def _load_captures(self) -> None:
        self.caps.clear()
        cs = self._capture_set()
        desc = self._descriptions()
        offset = self.job.doc_time_offset() if self.job else 0.0
        n = 0
        for c in (cs.captures if cs else []):
            img = self.captures_dir / c.file
            if not img.exists():
                continue
            a = desc.get(c.id)
            relevant = a.get("relevant", True) if a else True
            kind = KIND_LABELS.get((a or {}).get("kind", ""), "") if a else ""
            label = format_clock(c.t + offset) + (tr(" · {kind}", kind = kind) if kind else "") + (tr(" · a mano") if c.manual else "")
            it = QListWidgetItem(QIcon(QPixmap(str(img))), label)
            it.setData(Qt.ItemDataRole.UserRole, (c.id, relevant, c.manual))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if cs.is_selected(c, relevant) else Qt.CheckState.Unchecked)
            tip = []
            if a:
                if a.get("title"):
                    tip.append(a["title"])
                if a.get("description"):
                    tip.append(a["description"])
                if not relevant:
                    tip.append(tr("La IA la consideró no relevante (personas, videollamada o pantalla vacía)."))
            it.setToolTip("\n".join(tip) or tr("Sin descripción (no se ha analizado con IA)."))
            self.caps.addItem(it)
            n += 1
        self.caps.setVisible(n > 0)
        self.empty_caps.setVisible(n == 0)

    def _cap_toggled(self, item: QListWidgetItem) -> None:
        if self._loading or self.job is None:
            return
        cid, relevant, manual = item.data(Qt.ItemDataRole.UserRole)
        cs = self._capture_set()
        if cs is None:
            return
        on = item.checkState() == Qt.CheckState.Checked
        if on:
            if cid in cs.excluded:
                cs.excluded.remove(cid)
            if not relevant and not manual and cid not in cs.included:
                cs.included.append(cid)
        else:
            if cid not in cs.excluded:
                cs.excluded.append(cid)
            if cid in cs.included:
                cs.included.remove(cid)
        cs.save_selection(self.captures_dir)
        self._refresh_status()

    def _cap_menu(self, pos) -> None:
        item = self.caps.itemAt(pos)
        if item is None:
            return
        cid, _rel, manual = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        open_act = menu.addAction(tr("Ver a tamaño completo"))
        del_act = menu.addAction(tr("Eliminar esta captura")) if manual else None
        act = menu.exec(self.caps.viewport().mapToGlobal(pos))
        if act is open_act:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            cs = self._capture_set()
            cap = cs.by_id(cid) if cs else None
            if cap:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.captures_dir / cap.file)))
        elif del_act is not None and act is del_act:
            scenes.remove_manual(self.captures_dir, cid)
            self.reload()

    def add_frame(self, ffmpeg_tools, at_work: float) -> None:
        """Captura el fotograma ``at_work`` (segundos del medio de trabajo) y lo marca para el informe."""
        assert self.job is not None
        media = self.job.work_media()
        if media is None:
            raise ValueError(tr("sin vídeo"))
        scenes.add_manual(ffmpeg_tools, media, at_work, self.captures_dir)
        self.reload()

    # --- textos -------------------------------------------------------------
    def _clear_texts(self) -> None:
        while self.texts_layout.count():
            w = self.texts_layout.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._section_editors = []

    def _load_texts(self) -> None:
        self._clear_texts()
        self._dirty_texts = False
        self._report = an.load_effective_report(self.job, apply_selection=False) if self.job else None
        data = an.load_report_data(self.job) if self.job else None
        self._base_key = data.get("key") if data else None
        if self._report is None:
            msg = QLabel(tr("Los textos aparecerán aquí cuando el trabajo tenga resumen, informe o guía."))
            msg.setObjectName("Muted")
            msg.setWordWrap(True)
            self.texts_layout.addWidget(msg)
            self.texts_layout.addStretch(1)
            return
        r = self._report
        offset = self.job.doc_time_offset()
        hint = QLabel(tr("Corrige lo que quieras: los cambios se guardan aparte y no se pierden si vuelves a "
                      "crear los documentos. En las tablas, Supr borra la fila seleccionada; el tipo puede ser "
                      "cita, paráfrasis, observación o inferencia."))
        hint.setObjectName("Faint")
        hint.setWordWrap(True)
        self.texts_layout.addWidget(hint)
        self.title_edit = QLineEdit(r.title)
        self.title_edit.setPlaceholderText(tr("Título"))
        self.texts_layout.addWidget(self.title_edit)
        self.texts_layout.addWidget(QLabel(tr("Resumen ejecutivo (una idea por línea)")))
        self.exec_edit = QPlainTextEdit("\n".join(r.executive_summary))
        self.exec_edit.setFixedHeight(110)
        self.texts_layout.addWidget(self.exec_edit)
        for sec in r.sections:
            ed = _SectionEditor(sec, offset)
            self._section_editors.append(ed)
            self.texts_layout.addWidget(ed)
        self.texts_layout.addStretch(1)
        for w in [self.title_edit]:
            w.textEdited.connect(self._mark_dirty)
        self.exec_edit.textChanged.connect(self._mark_dirty)
        for ed in self._section_editors:
            ed.heading.textEdited.connect(self._mark_dirty)
            ed.summary.textChanged.connect(self._mark_dirty)
            for tbl in (ed.points, ed.steps):
                if tbl is not None:
                    tbl.itemChanged.connect(self._mark_dirty)
                    tbl.model().rowsRemoved.connect(self._mark_dirty)

    def _mark_dirty(self, *_a) -> None:
        if not self._loading:
            self._dirty_texts = True
            self._refresh_status()

    def edited_report(self) -> Report | None:
        if self._report is None:
            return None
        r = self._report
        return Report(
            title=self.title_edit.text().strip() or r.title, mode=r.mode, language=r.language, engine=r.engine,
            executive_summary=[x.strip() for x in self.exec_edit.toPlainText().splitlines() if x.strip()],
            sections=[ed.value() for ed in self._section_editors],
            captures=dict(r.captures), verification=dict(r.verification), source=dict(r.source),
        )

    def save_texts(self, quiet: bool = False) -> bool:
        if self.job is None or self._report is None:
            return False
        if not self._dirty_texts:
            return True
        try:
            an.save_edited_report(self.job, self.edited_report(), self._base_key)
        except Exception as exc:  # noqa: BLE001 - mensaje al usuario sin trazas
            if not quiet:
                QMessageBox.warning(self, tr("Guardar textos"), tr("No se han podido guardar los cambios.\n{exc}", exc = exc))
            return False
        self._dirty_texts = False
        self._refresh_status()
        return True

    def _discard(self) -> None:
        if self.job is None:
            return
        if QMessageBox.question(self, tr("Volver al texto automático"),
                                tr("Se descartarán tus cambios en los textos del informe. ¿Continuar?")) \
                != QMessageBox.StandardButton.Yes:
            return
        an.discard_edited_report(self.job)
        self.reload()

    def _apply(self) -> None:
        if self._dirty_texts and not self.save_texts():
            return
        self.apply_requested.emit()

    # --- estado ---------------------------------------------------------------
    def needs_reanalysis(self) -> int:
        """Capturas añadidas que el análisis actual no conoce (obligan a volver a analizar)."""
        if self.job is None:
            return 0
        cs = self._capture_set()
        data = an.load_report_data(self.job)
        if cs is None or data is None:
            return 0
        known = set(data["report"].get("captures", {}))
        return sum(1 for c in cs.captures if c.id not in cs.excluded and (c.manual or c.id in cs.included)
                   and c.id not in known)

    def _refresh_status(self) -> None:
        if self.job is None:
            return
        parts = []
        if self._dirty_texts:
            parts.append(tr("Hay cambios en los textos sin guardar."))
        elif self._report is not None and an.has_edited_report(self.job):
            parts.append(tr("Los documentos usan tus textos revisados."))
        n = self.needs_reanalysis()
        if n:
            parts.append(tr("Has añadido {n} captura{v}: al actualizar se volverá a analizar " "el vídeo para escribir sobre ella", n = n, v = 's' if n != 1 else '') + ("s" if n != 1 else "") + tr(" (puede tardar)")
                         + (tr("; tus textos revisados se guardarán aparte y habrá que repasarlos.")
                            if an.has_edited_report(self.job) else "."))
        else:
            parts.append(tr("«Actualizar documentos» vuelve a crear el Word/PDF con esta selección en unos segundos."))
        self.status.setText(" ".join(parts))
        self.discard_btn.setEnabled(self._report is not None and (self._dirty_texts or an.has_edited_report(self.job)))
        self.save_btn.setEnabled(self._dirty_texts)
        wants = self.job.options.wants_documents or self.job.options.wants_captures
        self.apply_btn.setEnabled(bool(wants))
