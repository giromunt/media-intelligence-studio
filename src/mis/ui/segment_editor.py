"""Editor de subtítulos sincronizado con el reproductor.

- Clic en una fila: el vídeo salta a ese segmento.
- Durante la reproducción se resalta el segmento que suena y el subtítulo se
  dibuja sobre el vídeo con el estilo de incrustación.
- Ajuste de tiempos al instante actual del vídeo y desplazamientos de ±0,1 s.
- Deshacer/rehacer, buscar y reemplazar.
- Las correcciones se guardan aparte (``*.edited.json``); el resultado
  automático nunca se sobrescribe.
"""

from __future__ import annotations
from mis.i18n import tr

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QStandardItem, QStandardItemModel, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QDialog,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from pathlib import Path

from mis.core import languages
from mis.core.config import Settings
from mis.jobs import documents as docs
from mis.jobs.model import Job
from mis.subtitles.formats import format_timestamp as _fmt_ts, parse_timestamp
from mis.subtitles.model import Segment, SubtitleDocument
from mis.ui.layout import flow_row
from mis.ui.player import Player
from mis.ui.theme import C, mono_font

COL_START, COL_END, COL_ORIG, COL_TR, COL_FLAGS, COL_SPK = range(6)
ROLE_SPEAKER = Qt.ItemDataRole.UserRole + 2
ROLE_COMMITTED = Qt.ItemDataRole.UserRole + 1
NUDGE = 0.1



def playable_media(job: Job | None) -> Path | None:
    """Archivo que se carga en el reproductor. Si el original está en una unidad de red que no
    responde (o ya no existe) y el trabajo solo tiene audio, se usa la copia de trabajo local
    (``work/audio.wav``): así un NAS dormido nunca deja la aplicación parada."""
    from mis.core import reach

    if job is None or not job.has_media():
        return None
    media = job.media_file()
    if media is not None and (not reach.is_remote(media) or reach.exists(media)):
        return media
    local = job.work_dir / "audio.wav" if job.dir else None
    if local is not None and not job.has_video_stream() and local.exists():
        return local
    return media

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


def format_timestamp(t: float) -> str:
    """Tiempo para la tabla: sin horas si no hacen falta (01:23,450)."""
    return _fmt_ts(t, ",", always_hours=False)


def _fit(btn: QPushButton) -> None:
    """Evita que el texto del botón se recorte cuando el panel se estrecha."""
    btn.setMinimumWidth(btn.fontMetrics().horizontalAdvance(btn.text()) + 34)


class _SetCell(QUndoCommand):
    def __init__(self, editor: "SegmentEditor", row: int, col: int, old: str, new: str) -> None:
        super().__init__(tr("Editar fila {v}", v = row + 1))
        self.editor, self.row, self.col, self.old, self.new = editor, row, col, old, new
        self._first = True

    def redo(self) -> None:
        if self._first:  # el cambio ya está aplicado en el modelo
            self._first = False
            return
        self.editor._apply(self.row, self.col, self.new)

    def undo(self) -> None:
        self.editor._apply(self.row, self.col, self.old)


class SegmentEditor(QWidget):
    saved = Signal()
    regenerate_requested = Signal()
    trim_requested = Signal(object, object)  # inicio, fin en segundos del original (None = sin límite)
    frame_requested = Signal(float)  # captura para el informe, en segundos del medio de trabajo

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.job: Job | None = None
        self.settings: Settings | None = None
        self.orig: SubtitleDocument | None = None
        self.trans: SubtitleDocument | None = None
        self._dirty_orig = False
        self._dirty_tr = False
        self._loading = False
        self._current_row = -1
        self.offset = 0.0  # subtítulos → archivo reproducido (por recorte)
        self.spk = None  # SpeakerData del trabajo, si identifica hablantes
        self.mark_in: float | None = None  # en segundos del archivo reproducido
        self.mark_out: float | None = None
        self.undo = QUndoStack(self)
        self.undo.cleanChanged.connect(lambda _c: self._update_buttons())

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(10)
        outer.addWidget(split)
        self.split = split

        # --- Reproductor -----------------------------------------------------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 4, 0)
        ll.setSpacing(8)
        self.player = Player()
        self.player.position_changed.connect(self._on_position)
        ll.addWidget(self.player, 1)
        self._player_col = ll
        self.show_lang_label = QLabel(tr("Subtítulo en pantalla"))
        self.show_lang = QComboBox()
        self.show_lang.addItem(tr("Traducción"), "tr")
        self.show_lang.addItem(tr("Original"), "orig")
        self.show_lang.currentIndexChanged.connect(self._push_cues)
        self.follow = QCheckBox(tr("Seguir la reproducción"))
        self.follow.setChecked(True)
        self.show_lang.setToolTip(tr("El subtítulo se dibuja sobre el vídeo con el estilo de Ajustes › Subtítulos"))
        self.names_btn = QPushButton(tr("Nombres de hablantes…"))
        self.names_btn.setProperty("kind", "flat")
        self.names_btn.setToolTip(tr("Pon nombre a cada voz («Hablante 1» → «Ana»)"))
        self.names_btn.clicked.connect(self._rename_speakers)
        self.names_btn.setVisible(False)
        self.view_row = flow_row(self.show_lang_label, self.show_lang, self.follow, self.names_btn, hspacing=8)
        ll.addWidget(self.view_row)

        self.set_start_btn = QPushButton(tr("Inicio = ahora"))
        self.set_start_btn.setToolTip(tr("Pone el inicio de la línea seleccionada en el instante actual del vídeo (Ctrl+[)"))
        self.set_start_btn.clicked.connect(lambda: self.set_time_now(COL_START))
        self.set_end_btn = QPushButton(tr("Fin = ahora"))
        self.set_end_btn.setToolTip(tr("Pone el final de la línea seleccionada en el instante actual del vídeo (Ctrl+])"))
        self.set_end_btn.clicked.connect(lambda: self.set_time_now(COL_END))
        self.earlier_btn = QPushButton("−0,1 s")
        self.earlier_btn.setToolTip(tr("Adelanta la línea seleccionada una décima de segundo"))
        self.earlier_btn.clicked.connect(lambda: self.shift_selected(-NUDGE))
        self.later_btn = QPushButton("+0,1 s")
        self.later_btn.setToolTip(tr("Retrasa la línea seleccionada una décima de segundo"))
        self.later_btn.clicked.connect(lambda: self.shift_selected(NUDGE))
        tl = QLabel(tr("Línea seleccionada:"))
        tl.setObjectName("Muted")
        self._timing_label = tl
        self.timing_row = flow_row(tl, self.set_start_btn, self.set_end_btn, self.earlier_btn, self.later_btn)
        ll.addWidget(self.timing_row)

        trim_box = QFrame()
        trim_box.setObjectName("TrimBox")
        trim_box.setStyleSheet(f"#TrimBox {{ background:{C['surface']}; border:1px solid {C['line']}; border-radius:8px; }}"
                               "#TrimBox QLabel { background: transparent; border: none; }")
        tb = QVBoxLayout(trim_box)
        tb.setContentsMargins(10, 8, 10, 8)
        tb.setSpacing(6)
        tt = QLabel(tr("Recorte"))
        tt.setStyleSheet("font-weight:600;")
        self.trim_label = QLabel(tr("Vídeo completo"))
        self.trim_label.setObjectName("Muted")
        self.trim_label.setWordWrap(True)
        head = QHBoxLayout()
        head.addWidget(tt)
        head.addWidget(self.trim_label, 1)
        tb.addLayout(head)
        self.in_btn = QPushButton(tr("Entrada = ahora"))
        self.in_btn.setToolTip(tr("Marca el inicio del tramo en el instante actual del vídeo (Ctrl+I)"))
        self.in_btn.clicked.connect(lambda: self.set_mark("in"))
        self.out_btn = QPushButton(tr("Salida = ahora"))
        self.out_btn.setToolTip(tr("Marca el final del tramo en el instante actual del vídeo (Ctrl+O)"))
        self.out_btn.clicked.connect(lambda: self.set_mark("out"))
        self.clear_trim_btn = QPushButton(tr("Vídeo completo"))
        self.clear_trim_btn.setProperty("kind", "flat")
        self.clear_trim_btn.setToolTip(tr("Quita las marcas de entrada y salida"))
        self.clear_trim_btn.clicked.connect(self.clear_marks)
        self.apply_trim_btn = QPushButton(tr("Aplicar recorte"))
        self.apply_trim_btn.setProperty("kind", "primary")
        self.apply_trim_btn.clicked.connect(self._apply_trim)
        self.frame_btn = QPushButton(tr("Capturar fotograma"))
        self.frame_btn.setToolTip(tr("Añade la imagen actual del vídeo a las capturas del informe (pestaña Informe)"))
        self.frame_btn.clicked.connect(lambda: self.frame_requested.emit(self.player.position - self.offset))
        tb.addWidget(flow_row(self.in_btn, self.out_btn, self.clear_trim_btn, self.apply_trim_btn, self.frame_btn))
        ll.addWidget(trim_box)
        self.trim_box = trim_box
        self.player.duration_changed.connect(lambda _d: self._refresh_trim())
        split.addWidget(left)

        # --- Tabla y herramientas -------------------------------------------
        right = QWidget()
        lay = QVBoxLayout(right)
        lay.setContentsMargins(4, 0, 0, 0)
        lay.setSpacing(8)
        self.lang = QComboBox()
        self.lang.setMinimumContentsLength(12)
        self.lang.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.lang.currentIndexChanged.connect(self._load_translation)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Buscar (Ctrl+F)"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.setFixedWidth(200)
        self.only_flagged = QCheckBox(tr("Solo para revisar"))
        self.only_flagged.toggled.connect(self._filter)
        self.replace_toggle = QPushButton(tr("Reemplazar…"))
        self.replace_toggle.setCheckable(True)
        self.replace_toggle.toggled.connect(lambda on: self.replace_bar.setVisible(on))
        self.undo_btn = QPushButton(tr("Deshacer"))
        self.undo_btn.setToolTip(tr("Deshacer (Ctrl+Z)"))
        self.undo_btn.clicked.connect(self.undo.undo)
        self.redo_btn = QPushButton(tr("Rehacer"))
        self.redo_btn.setToolTip(tr("Rehacer (Ctrl+Y)"))
        self.redo_btn.clicked.connect(self.undo.redo)
        self.undo.canUndoChanged.connect(self.undo_btn.setEnabled)
        self.undo.canRedoChanged.connect(self.redo_btn.setEnabled)
        self.undo_btn.setEnabled(False)
        self.redo_btn.setEnabled(False)
        cmp_label = QLabel(tr("Comparar con"))
        self.alt_btn = QPushButton(tr("Otra traducción…"))
        self.alt_btn.setToolTip(tr("Traduce las frases seleccionadas con el otro motor (Aina o el modelo de Ollama) "
                                "y elige cuál prefieres"))
        self.alt_btn.clicked.connect(self._compare_engines)
        self.alt_btn.setVisible(False)
        lay.addWidget(flow_row(cmp_label, self.lang, self.alt_btn, self.search, self.only_flagged, self.replace_toggle,
                               self.undo_btn, self.redo_btn, hspacing=8))

        self.replace_bar = QFrame()
        rl = QVBoxLayout(self.replace_bar)
        rl.setContentsMargins(0, 0, 0, 0)
        self.replace_with = QLineEdit()
        self.replace_with.setPlaceholderText(tr("Reemplazar por"))
        self.replace_with.setFixedWidth(200)
        self.replace_scope = QComboBox()
        self.replace_scope.addItem(tr("en la traducción"), [COL_TR])
        self.replace_scope.addItem(tr("en el original"), [COL_ORIG])
        self.replace_scope.addItem(tr("en ambos"), [COL_ORIG, COL_TR])
        self.case = QCheckBox(tr("Mayúsculas exactas"))
        do_replace = QPushButton(tr("Reemplazar todo"))
        do_replace.clicked.connect(self.replace_all)
        rl.addWidget(flow_row(QLabel(tr("Reemplazar lo buscado por")), self.replace_with, self.replace_scope, self.case,
                              do_replace, hspacing=8))
        self.replace_bar.setVisible(False)
        lay.addWidget(self.replace_bar)

        self.model = QStandardItemModel(0, 6)
        self.model.setHorizontalHeaderLabels([tr("Inicio"), tr("Fin"), tr("Original"), tr("Traducción"), tr("Revisar"), tr("Hablante")])
        self.model.itemChanged.connect(self._changed)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegate(_MultilineDelegate(self.table))
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(True)
        self.table.setMinimumSize(260, 140)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.table.clicked.connect(self._row_clicked)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_START, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_END, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_ORIG, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_TR, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_FLAGS, QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(False)
        self.table.setColumnWidth(COL_FLAGS, 120)
        hh.setSectionResizeMode(COL_SPK, QHeaderView.ResizeMode.ResizeToContents)
        hh.moveSection(hh.visualIndex(COL_SPK), 2)  # después de Inicio/Fin
        self.table.setColumnHidden(COL_SPK, True)
        self.table.doubleClicked.connect(self._speaker_clicked)
        lay.addWidget(self.table, 1)

        self.info = QLabel()
        self.info.setObjectName("Muted")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.discard_btn = QPushButton(tr("Descartar correcciones"))
        self.discard_btn.setProperty("kind", "flat")
        self.discard_btn.clicked.connect(self._discard)
        self.save_btn = QPushButton(tr("Guardar correcciones"))
        self.save_btn.setToolTip(tr("Guardar (Ctrl+S)"))
        self.save_btn.clicked.connect(self.save)
        self.regen_btn = QPushButton(tr("Regenerar archivos"))
        self.regen_btn.setProperty("kind", "primary")
        self.regen_btn.setToolTip(tr("Vuelve a crear SRT, VTT, TXT y vídeos con las correcciones, reutilizando lo ya procesado."))
        self.regen_btn.clicked.connect(self._regenerate)
        lay.addWidget(flow_row(self.save_btn, self.regen_btn, self.discard_btn))
        split.addWidget(right)
        self.right = right
        split.setSizes([430, 790])
        split.setStretchFactor(1, 1)
        self._orientation_set = False
        self._user_split = False
        split.splitterMoved.connect(lambda *_: setattr(self, "_user_split", True))

        for keys, fn in (
            (QKeySequence.StandardKey.Undo, self.undo.undo),
            (QKeySequence.StandardKey.Redo, self.undo.redo),
            (QKeySequence.StandardKey.Find, lambda: self.search.setFocus()),
            (QKeySequence.StandardKey.Save, self.save),
            (QKeySequence("Ctrl+Space"), self.player.toggle),
            (QKeySequence("Ctrl+["), lambda: self.set_time_now(COL_START)),
            (QKeySequence("Ctrl+]"), lambda: self.set_time_now(COL_END)),
            (QKeySequence("Ctrl+I"), lambda: self.set_mark("in")),
            (QKeySequence("Ctrl+O"), lambda: self.set_mark("out")),
        ):
            sc = QShortcut(keys, self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        self._update_buttons()

    # ------------------------------------------------------------------
    # Adaptación al tamaño
    # ------------------------------------------------------------------
    STACK_BELOW = 720  # solo en paneles muy estrechos el vídeo va encima de la tabla

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._adapt_orientation()

    def _adapt_orientation(self) -> None:
        want = Qt.Orientation.Vertical if self.width() < self.STACK_BELOW else Qt.Orientation.Horizontal
        changed = self.split.orientation() != want or not self._orientation_set
        if not changed and self._user_split:
            return  # respetar el reparto que haya elegido el usuario
        if changed:
            self._user_split = False
        self._orientation_set = True
        self.split.setOrientation(want)
        if want == Qt.Orientation.Vertical:
            h = max(400, self.height())
            self.split.setSizes([int(h * 0.45), int(h * 0.55)])
        else:
            w = max(700, self.width())
            left = 0.36 if self.right.isVisible() or not self._orientation_set else 1.0
            self.split.setSizes([int(w * left), int(w * (1 - left))])

    # ------------------------------------------------------------------
    # Carga
    # ------------------------------------------------------------------
    def set_settings(self, settings: Settings) -> None:
        self.settings = settings
        self.player.set_settings(settings)

    def has_unsaved(self) -> bool:
        return self._dirty_orig or self._dirty_tr

    def set_job(self, job: Job | None, force: bool = False) -> None:
        same = self.job is not None and job is not None and self.job.id == job.id
        if same and not force and self.has_unsaved():
            self.job = job
            return
        media = playable_media(job)
        # También al terminar la descarga del mismo trabajo: antes el reproductor se quedaba
        # con «no tiene vídeo» porque solo se cargaba al cambiar de trabajo.
        if not same or media != getattr(self, "_media", None):
            self.player.load(media)
        self._media = media
        self.job = job
        self._load_marks()
        self._loading = True
        current_lang = self.lang.currentData() if same else None
        self.lang.blockSignals(True)
        self.lang.clear()
        self.lang.addItem(tr("Sin traducción"), "")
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

    # ------------------------------------------------------------------
    # Recorte
    # ------------------------------------------------------------------
    def _load_marks(self) -> None:
        job = self.job
        self.offset = job.player_offset() if job else 0.0
        media_only = bool(job and job.options.media_only)
        self.right.setVisible(not media_only)
        self.view_row.setVisible(not media_only)
        self.trim_box.setVisible(bool(job and job.has_media()))
        self._timing_row_visible(not media_only)
        self.mark_in = self.mark_out = None
        if job and job.options.trimmed:
            off = job.media_offset()
            self.mark_in = max(0.0, (job.options.trim_start or 0.0) - off) if job.options.trim_start is not None else None
            self.mark_out = (job.options.trim_end - off) if job.options.trim_end is not None else None
        self._refresh_trim()

    def _timing_row_visible(self, on: bool) -> None:
        self.timing_row.setVisible(on)

    def set_mark(self, which: str) -> None:
        t = self.player.position
        if which == "in":
            if self.mark_out is not None and t >= self.mark_out - 0.5:
                QMessageBox.information(self, tr("Recorte"), tr("La entrada debe quedar antes de la salida."))
                return
            self.mark_in = t
        else:
            if t <= (self.mark_in or 0.0) + 0.5:
                QMessageBox.information(self, tr("Recorte"), tr("La salida debe quedar después de la entrada."))
                return
            self.mark_out = t
        self._refresh_trim()

    def clear_marks(self) -> None:
        self.mark_in = self.mark_out = None
        self._refresh_trim()

    def _marks_changed(self) -> bool:
        job = self.job
        if not job:
            return False
        off = job.media_offset()
        cur_in = None if self.mark_in is None or self.mark_in < 0.05 else round(self.mark_in + off, 2)
        cur_out = None if self.mark_out is None else round(self.mark_out + off, 2)
        o = job.options
        old_in = None if not o.trim_start else round(o.trim_start, 2)
        old_out = None if o.trim_end is None else round(o.trim_end, 2)
        return (cur_in, cur_out) != (old_in, old_out)

    def _refresh_trim(self) -> None:
        from mis.subtitles.formats import format_clock

        if self.mark_in is None and self.mark_out is None:
            self.trim_label.setText(tr("Vídeo completo. Marca la entrada y la salida mientras lo ves."))
            self.player.set_trim_range(None, None)
        else:
            a = self.mark_in or 0.0
            b = self.mark_out if self.mark_out is not None else self.player.duration
            off = self.job.media_offset() if self.job else 0.0
            self.trim_label.setText(f"{format_clock(a + off)} – {format_clock(b + off) if b else 'final'}"
                                    + (f"  ({format_clock(max(0.0, b - a))})" if b else ""))
            self.player.set_trim_range(a, b if b else None)
        changed = self._marks_changed()
        self.apply_trim_btn.setEnabled(changed)
        self.clear_trim_btn.setVisible(self.mark_in is not None or self.mark_out is not None)

    def _apply_trim(self) -> None:
        if not self.job:
            return
        off = self.job.media_offset()
        start = None if self.mark_in is None or self.mark_in < 0.05 else self.mark_in + off
        end = None if self.mark_out is None else self.mark_out + off
        self.trim_requested.emit(start, end)

    def _load_translation(self) -> None:
        job = self.job
        code = self.lang.currentData()
        self.trans = docs.load_translation(job, code) if (job and code) else None
        self.alt_btn.setVisible(self.trans is not None)
        self._fill()

    def _fill(self) -> None:
        self._loading = True
        self.model.removeRows(0, self.model.rowCount())
        mono = mono_font(9)
        segs = self.orig.segments if self.orig else []
        tsegs = self.trans.segments if self.trans and len(self.trans.segments) == len(segs) else None
        self._load_speakers()
        spk_ids = self.spk.ids_for(segs) if self.spk else None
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
            fl = QStandardItem("\n".join(flags))
            fl.setEditable(False)
            if flags:
                fl.setForeground(QColor(C["error"]))
                fl.setToolTip("\n".join(flags))
                tr_item.setBackground(QColor(C["signal_soft"]))
            row.append(fl)
            sid = spk_ids[i] if spk_ids else None
            sp = QStandardItem((self.spk.name(sid) or "") if self.spk else "")
            sp.setEditable(False)
            sp.setData(sid, ROLE_SPEAKER)
            sp.setToolTip(tr("Doble clic para cambiar el hablante de esta frase"))
            row.append(sp)
            for it in row:
                it.setData(it.text(), ROLE_COMMITTED)
            self.model.appendRow(row)
        self.table.setColumnHidden(COL_TR, tsegs is None)
        any_flags = bool(tsegs) and any(sg.flags for sg in tsegs)
        self.table.setColumnHidden(COL_FLAGS, not any_flags)
        self.table.setColumnHidden(COL_SPK, self.spk is None)
        self.names_btn.setVisible(self.spk is not None)
        self.table.resizeRowsToContents()
        self._dirty_orig = self._dirty_tr = False
        self._current_row = -1
        self.undo.clear()
        self._loading = False
        self._filter()
        self._update_info()
        self._update_buttons()
        self._push_cues()

    # ------------------------------------------------------------------
    # Hablantes
    # ------------------------------------------------------------------
    def _load_speakers(self) -> None:
        from mis.engines.speakers import SpeakerData

        self.spk = None
        if self.job is not None and self.job.options.speakers:
            self.spk = SpeakerData.load(self.job.work_dir)

    def _speaker_clicked(self, index) -> None:
        if index.column() != COL_SPK or self.spk is None or self.orig is None:
            return
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu

        row = index.row()
        seg = self.orig.segments[row]
        menu = QMenu(self)
        ids = self.spk.speaker_ids()
        acts = {menu.addAction(self.spk.name(i)): i for i in ids}
        new_id = tr("S{v}", v = max([int(i[1:]) for i in ids if i[1:].isdigit()] or [0]) + 1)
        acts[menu.addAction(f"Otra persona ({self.spk.name(new_id)})")] = new_id
        menu.addSeparator()
        auto = menu.addAction(tr("Automático"))
        act = menu.exec(QCursor.pos())
        if act is None:
            return
        self.spk.set_override(seg, None if act is auto else acts[act])
        self._save_speakers()

    def _save_speakers(self) -> None:
        assert self.spk is not None and self.job is not None
        self.spk.save(self.job.work_dir)
        ids = self.spk.ids_for(self.orig.segments) if self.orig else []
        self._loading = True
        for r, sid in enumerate(ids):
            it = self.model.item(r, COL_SPK)
            if it is not None:
                it.setText(self.spk.name(sid) or "")
                it.setData(sid, ROLE_SPEAKER)
        self._loading = False
        self.info.setText(tr("Hablantes actualizados. Pulsa «Regenerar archivos» para aplicarlo a TXT, subtítulos y documentos."))

    def _rename_speakers(self) -> None:
        if self.spk is None:
            return
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout

        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Nombres de hablantes"))
        form = QFormLayout(dlg)
        edits = {}
        for sid in self.spk.speaker_ids():
            ed = QLineEdit(self.spk.names.get(sid, ""))
            ed.setPlaceholderText(self.spk.name(sid))
            edits[sid] = ed
            form.addRow(tr("Voz {v}", v = sid[1:]), ed)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.spk.names = {sid: ed.text().strip() for sid, ed in edits.items() if ed.text().strip()}
        self._save_speakers()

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
        row += [txt, QStandardItem(""), QStandardItem(""), QStandardItem("")]
        self._loading = True
        self.model.appendRow(row)
        self._loading = False
        self.table.setColumnHidden(COL_TR, True)
        self.table.setColumnHidden(COL_FLAGS, True)
        self.table.scrollToBottom()
        self.info.setText(tr("Transcribiendo… {v} segmentos recibidos. Podrás corregirlos al terminar.", v = self.model.rowCount()))

    # ------------------------------------------------------------------
    # Edición
    # ------------------------------------------------------------------
    def _apply(self, row: int, col: int, text: str) -> None:
        """Cambio programático (deshacer/rehacer/herramientas) que no crea comando."""
        item = self.model.item(row, col)
        if item is None:
            return
        self._loading = True
        item.setText(text)
        item.setData(text, ROLE_COMMITTED)
        self._loading = False
        self._mark_dirty(col)
        self.table.resizeRowToContents(row)
        self._push_cues()

    def _edit(self, row: int, col: int, text: str) -> None:
        """Cambio de herramienta que sí se puede deshacer."""
        item = self.model.item(row, col)
        old = item.data(ROLE_COMMITTED)
        if old == text:
            return
        self._apply(row, col, text)
        self.undo.push(_SetCell(self, row, col, old, text))

    def _changed(self, item: QStandardItem) -> None:
        if self._loading:
            return
        old = item.data(ROLE_COMMITTED)
        new = item.text()
        if old == new:
            return
        if item.column() in (COL_START, COL_END):
            try:
                parse_timestamp(new)
            except ValueError:
                self._loading = True
                item.setText(old)
                self._loading = False
                QMessageBox.warning(self, tr("Tiempo no válido"), "Escribe el tiempo como 01:23,456 o 1:02:03,456.")
                return
        item.setData(new, ROLE_COMMITTED)
        self._mark_dirty(item.column())
        self.undo.push(_SetCell(self, item.row(), item.column(), old, new))
        self._push_cues()

    def _mark_dirty(self, col: int) -> None:
        if col == COL_TR:
            self._dirty_tr = True
        else:
            self._dirty_orig = True
        self._update_buttons()

    def selected_row(self) -> int:
        idx = self.table.currentIndex()
        return idx.row() if idx.isValid() else -1

    def set_time_now(self, col: int) -> None:
        row = self.selected_row()
        if row < 0:
            return
        t = self.player.position - self.offset
        if t < 0:
            QMessageBox.information(self, tr("Tiempo"), tr("El vídeo está antes del tramo recortado."))
            return
        start = parse_timestamp(self.model.item(row, COL_START).text())
        end = parse_timestamp(self.model.item(row, COL_END).text())
        if (col == COL_START and t >= end) or (col == COL_END and t <= start):
            QMessageBox.information(self, tr("Tiempo"), tr("El inicio debe quedar antes del final del segmento."))
            return
        self._edit(row, col, format_timestamp(t))

    def shift_selected(self, delta: float) -> None:
        row = self.selected_row()
        if row < 0:
            return
        self.undo.beginMacro(tr("Desplazar segmento"))
        for col in (COL_START, COL_END):
            t = parse_timestamp(self.model.item(row, col).text())
            self._edit(row, col, format_timestamp(max(0.0, t + delta)))
        self.undo.endMacro()

    def replace_all(self) -> int:
        needle = self.search.text()
        if not needle:
            QMessageBox.information(self, tr("Reemplazar"), tr("Escribe en «Buscar» el texto que quieres sustituir."))
            return 0
        repl = self.replace_with.text()
        cols = [c for c in self.replace_scope.currentData() if not self.table.isColumnHidden(c)]
        import re

        flags = 0 if self.case.isChecked() else re.IGNORECASE
        pattern = re.compile(re.escape(needle), flags)
        n = 0
        self.undo.beginMacro(tr("Reemplazar «{needle}»", needle = needle))
        for r in range(self.model.rowCount()):
            for c in cols:
                old = self.model.item(r, c).text()
                new, k = pattern.subn(repl, old)
                if k:
                    self._edit(r, c, new)
                    n += k
        self.undo.endMacro()
        self.info.setText(tr("{n} sustitucion{v} realizada{v2}. " "Puedes deshacerlo con Ctrl+Z.", n = n, v = 'es' if n != 1 else '', v2 = 's' if n != 1 else ''))
        return n

    # ------------------------------------------------------------------
    # Sincronización con el reproductor
    # ------------------------------------------------------------------
    def _cue_items(self) -> list[tuple[float, float, str]]:
        use_tr = self.show_lang.currentData() == "tr" and not self.table.isColumnHidden(COL_TR)
        col = COL_TR if use_tr else COL_ORIG
        items = []
        for r in range(self.model.rowCount()):
            try:
                s = parse_timestamp(self.model.item(r, COL_START).text())
                e = parse_timestamp(self.model.item(r, COL_END).text())
            except ValueError:
                continue
            items.append((s + self.offset, e + self.offset, self.model.item(r, col).text()))
        return items

    def _push_cues(self) -> None:
        if self.settings is not None:
            from mis.subtitles.formats import wrap_text

            items = [(s, e, wrap_text(t, self.settings.max_line_chars, self.settings.max_lines))
                     for s, e, t in self._cue_items()]
        else:
            items = self._cue_items()
        self.player.set_cues(items)

    def _row_clicked(self, index) -> None:
        try:
            t = parse_timestamp(self.model.item(index.row(), COL_START).text())
        except ValueError:
            return
        self.player.seek(t + self.offset)

    def _on_position(self, t: float) -> None:
        t -= self.offset
        row = -1
        for r in range(self.model.rowCount()):
            try:
                s = parse_timestamp(self.model.item(r, COL_START).text())
                e = parse_timestamp(self.model.item(r, COL_END).text())
            except ValueError:
                continue
            if s <= t < e:
                row = r
                break
        if row == self._current_row:
            return
        self._highlight(self._current_row, False)
        self._highlight(row, True)
        self._current_row = row
        if row >= 0 and self.follow.isChecked() and self.table.state() != QAbstractItemView.State.EditingState:
            self.table.scrollTo(self.model.index(row, COL_ORIG), QAbstractItemView.ScrollHint.EnsureVisible)

    def _highlight(self, row: int, on: bool) -> None:
        if row < 0 or row >= self.model.rowCount():
            return
        self._loading = True
        for c in (COL_START, COL_END):
            it = self.model.item(row, c)
            f = it.font()
            f.setBold(on)
            it.setFont(f)
            it.setForeground(QColor(C["ink"] if on else C["muted"]))
            it.setBackground(QColor(C["signal_soft"]) if on else QColor(0, 0, 0, 0))
        self._loading = False

    # ------------------------------------------------------------------
    def _filter(self) -> None:
        q = self.search.text().strip().lower()
        only = self.only_flagged.isChecked()
        for r in range(self.model.rowCount()):
            texts = " ".join((self.model.item(r, c).text() or "") for c in (COL_ORIG, COL_TR)).lower()
            flagged = bool(self.model.item(r, COL_FLAGS).text())
            self.table.setRowHidden(r, bool((q and q not in texts) or (only and not flagged)))

    def _update_info(self) -> None:
        if not self.job or not self.orig:
            self.info.setText(tr("La transcripción aparecerá aquí cuando el trabajo la genere."))
            return
        n = len(self.orig.segments)
        parts = [tr("{n} segmentos · original en {v}", n = n, v = languages.name(self.orig.language))]
        if docs.has_transcript_edits(self.job):
            parts.append(tr("transcripción corregida"))
        if self.trans:
            flagged = sum(1 for s in self.trans.segments if s.flags)
            if flagged:
                parts.append(tr("{flagged} traducciones para revisar", flagged = flagged))
        self.info.setText(" · ".join(parts) + ". Clic para ir al momento; doble clic para corregir.")

    def _compare_engines(self) -> None:
        from mis.core.config import Settings
        from mis.ui.compare_dialog import MAX_ROWS, CompareDialog, EnginePicker, alternatives

        if self.job is None or self.orig is None or self.trans is None:
            return
        settings = getattr(self, "settings", None) or Settings()
        lang = self.lang.currentData()
        src = self.job.original_language()
        options = alternatives(settings, src, lang, self.trans.meta.get("engine"))
        if not any(e["ok"] for e in options):
            QMessageBox.information(self, tr("Otra traducción"),
                                    "\n".join(e["why"] for e in options if e["why"]) or
                                    tr("No hay otro motor para este idioma."))
            return
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()}) or \
            sorted({i.row() for i in self.table.selectionModel().selectedIndexes()})
        if not rows:
            QMessageBox.information(self, tr("Otra traducción"),
                                    tr("Selecciona las frases que quieres comparar (Mayús o Ctrl + clic para varias)."))
            return
        if len(rows) > MAX_ROWS:
            rows = rows[:MAX_ROWS]
        originals = [Segment(self.orig.segments[r].start, self.orig.segments[r].end,
                             self.model.item(r, COL_ORIG).text()) for r in rows]
        current = [self.model.item(r, COL_TR).text() for r in rows]
        from mis.engines.translator import parse_glossary
        from mis.jobs.pipeline import merge_glossaries

        glossary = merge_glossaries(parse_glossary(settings.glossary), parse_glossary(self.job.options.glossary))
        picker = EnginePicker(options, self)
        if picker.exec() != QDialog.DialogCode.Accepted or not picker.selected():
            return
        engines = [(e["name"], e["factory"]) for e in picker.selected()]
        dlg = CompareDialog(settings, src, lang, engines, None, rows, originals, current,
                            self.job.doc_time_offset(), glossary, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen:
            for r, text in dlg.chosen.items():
                self.model.item(r, COL_TR).setText(text)  # cuenta como edición (se puede deshacer)
            self.info.setText(tr("{v} frases cambiadas por la otra traducción. Guarda para conservarlas.", v = len(dlg.chosen)))

    def _update_buttons(self) -> None:
        dirty = self.has_unsaved()
        self.save_btn.setEnabled(dirty)
        code = self.lang.currentData()
        has_edits = bool(self.job and (docs.has_transcript_edits(self.job) or
                                       (code and docs.has_translation_edits(self.job, code))))
        self.discard_btn.setVisible(has_edits and not dirty)
        self.regen_btn.setEnabled(bool(self.orig) and not dirty)
        editable = bool(self.orig)
        for w in (self.set_start_btn, self.set_end_btn, self.earlier_btn, self.later_btn):
            w.setEnabled(editable and self.player.play_btn.isEnabled() if w in (self.set_start_btn, self.set_end_btn)
                         else editable)

    # ------------------------------------------------------------------
    def _collect(self) -> tuple[list[Segment], list[str]]:
        segs: list[Segment] = []
        tr_texts: list[str] = []
        for r in range(self.model.rowCount()):
            start = parse_timestamp(self.model.item(r, COL_START).text())
            end = parse_timestamp(self.model.item(r, COL_END).text())
            if end <= start:
                raise ValueError(tr("Fila {v}: el final debe ser posterior al inicio.", v = r + 1))
            segs.append(Segment(start, end, self.model.item(r, COL_ORIG).text().strip()))
            tr_texts.append(self.model.item(r, COL_TR).text().strip())
        return segs, tr_texts

    def save(self) -> bool:
        if not self.job or not self.orig or not self.has_unsaved():
            return False
        try:
            segs, tr_texts = self._collect()
        except ValueError as exc:
            QMessageBox.warning(self, tr("Tiempo no válido"), tr("{exc}\nFormato esperado: 00:01:23,456", exc = exc))
            return False
        text_changed = any(a.text != b.text for a, b in zip(segs, self.orig.segments))
        if self._dirty_orig:
            if text_changed and (self.trans is not None or docs.available_translations(self.job)):
                ok = QMessageBox.question(
                    self, tr("Corregir el original"),
                    tr("Has cambiado el texto original. Al regenerar, las traducciones se volverán a calcular "
                    "a partir del texto corregido (las correcciones de traducción actuales se conservarán aparte).\n\n¿Guardar?"),
                )
                if ok != QMessageBox.StandardButton.Yes:
                    return False
            doc = SubtitleDocument(segs, self.orig.language, dict(self.orig.meta))
            docs.save_transcript_edits(self.job, doc)
            if self.spk is not None and self.spk.overrides and len(segs) == len(self.orig.segments):
                # Los cambios de hablante hechos a mano siguen a su frase aunque cambie el inicio.
                moved = {}
                for old, new in zip(self.orig.segments, segs):
                    k = str(int(round(old.start * 1000)))
                    if k in self.spk.overrides:
                        moved[str(int(round(new.start * 1000)))] = self.spk.overrides[k]
                self.spk.overrides = moved
                self.spk.save(self.job.work_dir)
        if self.trans is not None and self._dirty_tr:
            # Los tiempos de las traducciones siguen siempre a la transcripción.
            code = self.lang.currentData()
            tsegs = [Segment(s.start, s.end, t, list(o.flags)) for s, t, o in zip(segs, tr_texts, self.trans.segments)]
            docs.save_translation_edits(self.job, code, SubtitleDocument(tsegs, code, dict(self.trans.meta)))
        self.set_job(self.job, force=True)
        self.saved.emit()
        return True

    def _discard(self) -> None:
        if not self.job:
            return
        ok = QMessageBox.question(
            self, tr("Descartar correcciones"),
            tr("Se volverá a usar el resultado automático. Tus correcciones no se borran: se guardan como copia (.bak) "
            "en la carpeta del trabajo.\n\n¿Continuar?"),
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
