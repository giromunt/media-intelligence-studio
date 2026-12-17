"""Panel de detalle de un trabajo."""

from __future__ import annotations
from mis.i18n import tr

import json
import time
from pathlib import Path

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QMessageBox,
    QSizePolicy,
    QFormLayout,
    QMenu,
    QToolButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from mis.core import eta, languages
from mis.engines.downloader import QUALITY_LABELS
from mis.jobs.model import STAGE_ACTIVITY, STAGE_LABELS, STATUS_LABELS, Job, JobStatus, SourceKind, Stage
from mis.subtitles.formats import format_clock
from mis.ui.layout import flow_row, scrollable
from mis.ui.segment_editor import SegmentEditor
from mis.ui.theme import C, mono_font
from mis.ui.theme import logo_pixmap
from mis.ui.report_review import ReportReview
from mis.ui.widgets import LivePreview, StageStrip, StatusPill, job_thumbnail


def open_path(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def describe_source(job: Job) -> str:
    info = job.source_info
    bits = []
    if job.source_kind == SourceKind.URL.value:
        bits.append(info.get("extractor_key") or tr("Enlace web"))
        if info.get("uploader"):
            bits.append(info["uploader"])
    elif job.source_kind == SourceKind.BOOK.value:
        bits.append(tr("Libro EPUB"))
        if info.get("language"):
            bits.append(languages.name(info["language"]))
        if info.get("words"):
            bits.append(f"{info['words']:,} palabras".replace(",", "."))
    elif job.source_kind == SourceKind.SUBTITLES.value:
        bits.append(tr("Solo subtítulos"))
    else:
        bits.append(tr("Archivo local"))
    if info.get("duration"):
        bits.append(format_clock(info["duration"]))
    if info.get("has_video"):
        bits.append(f"{info.get('width')}×{info.get('height')}")
    elif info.get("has_audio"):
        bits.append(tr("solo audio"))
    clip = job.clip_info()
    if clip:
        bits.append(tr("recorte {v}–{v2}", v = format_clock(clip['start']), v2 = format_clock(clip['end'])))
    if job.options.media_only:
        bits.append(tr("solo {v} · {v2}", v = 'audio' if job.options.is_audio_format else tr('vídeo'), v2 = job.options.output_format.upper()))
    else:
        lang = job.original_language()
        if lang:
            bits.append(languages.name(lang))
    return "  ·  ".join(str(b) for b in bits if b)


class JobView(QWidget):
    run_requested = Signal(str)
    cancel_requested = Signal(str)
    remove_requested = Signal(str)
    show_new_job = Signal()
    EMPTY = {
        "media": (tr("Añade un vídeo para empezar"),
                  tr("Pega un enlace de YouTube o X en la barra superior, o arrastra aquí vídeos, audios o subtítulos. "
                  "Todo se procesa en este ordenador."), tr("Nuevo trabajo")),
        "books": (tr("Añade un libro para empezar"),
                  tr("Elige un libro EPUB (o arrástralo aquí) y el idioma al que quieres traducirlo. Se conserva el "
                  "formato y todo se procesa en este ordenador."), tr("Traducir un libro…")),
    }

    def set_empty_mode(self, module: str | None) -> None:
        title, text, button = self.EMPTY["books" if module == "books" else "media"]
        self.empty_title.setText(title)
        self.empty_text.setText(text)
        self.empty_btn.setText(button)
    options_requested = Signal(str)
    redo_requested = Signal(str, str)  # id, etapa
    trim_requested = Signal(str, object, object)  # id, inicio, fin

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.job: Job | None = None
        self.settings = None  # lo asigna la ventana principal (para estimar el tiempo restante)
        self._eta = eta.Eta()
        self._started_at: float | None = None
        self._log_loaded_for: str | None = None

        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.stack)

        # --- Estado vacío ------------------------------------------------------
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.addStretch(2)
        logo = QLabel()
        logo.setPixmap(logo_pixmap(104))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(logo)
        el.addSpacing(14)
        t = self.empty_title = QLabel(tr("Añade un vídeo para empezar"))
        t.setObjectName("EmptyTitle")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d = self.empty_text = QLabel(self.EMPTY["media"][1])
        d.setObjectName("Muted")
        d.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d.setWordWrap(True)
        d.setMaximumWidth(520)
        b = self.empty_btn = QPushButton(tr("Nuevo trabajo"))
        b.setProperty("kind", "primary")
        b.clicked.connect(self.show_new_job.emit)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(b)
        row.addStretch(1)
        el.addWidget(t)
        el.addSpacing(6)
        el.addWidget(d, 0, Qt.AlignmentFlag.AlignHCenter)
        el.addSpacing(14)
        el.addLayout(row)
        el.addStretch(3)
        self.stack.addWidget(empty)

        # --- Detalle -------------------------------------------------------------
        detail = QWidget()
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(0)

        header = QFrame()
        header.setObjectName("DetailHeader")
        hrow = QHBoxLayout(header)
        hrow.setContentsMargins(20, 14, 20, 8)
        hrow.setSpacing(18)
        self.poster = QLabel()
        self.poster.setObjectName("Poster")
        self.poster.setFixedSize(176, 99)
        hrow.addWidget(self.poster, 0, Qt.AlignmentFlag.AlignTop)
        hcol = QWidget()
        hrow.addWidget(hcol, 1)
        hl = QVBoxLayout(hcol)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)
        top = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("JobTitle")
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._full_title = ""
        top.addWidget(self.title, 1)
        self.pill = StatusPill()
        top.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignTop)
        hl.addLayout(top)
        self.subtitle = QLabel()
        self.subtitle.setObjectName("Muted")
        self.subtitle.setWordWrap(True)
        hl.addWidget(self.subtitle)

        self.run_btn = QPushButton(tr("Procesar"))
        self.run_btn.setProperty("kind", "primary")
        self.run_btn.clicked.connect(lambda: self.job and self.run_requested.emit(self.job.id))
        self.cancel_btn = QPushButton(tr("Cancelar"))
        self.cancel_btn.clicked.connect(lambda: self.job and self.cancel_requested.emit(self.job.id))
        self.options_btn = QPushButton(tr("Opciones…"))
        self.options_btn.setToolTip(tr("Cambiar idiomas, modelo o vídeo de este trabajo y volver a procesarlo"))
        self.options_btn.clicked.connect(lambda: self.job and self.options_requested.emit(self.job.id))
        self.redo_btn = QToolButton()
        self.redo_btn.setText(tr("Rehacer"))
        self.redo_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.redo_btn.setStyleSheet(
            f"QToolButton {{ background:{C['surface']}; border:1px solid {C['line']}; border-radius:6px; padding:6px 12px; }}"
            f"QToolButton:hover {{ border-color:{C['faint']}; }} QToolButton::menu-indicator {{ image: none; }}"
        )
        menu = QMenu(self.redo_btn)
        self._redo_actions: dict = {}
        menu.aboutToShow.connect(self._refresh_redo_menu)
        for stage, label in (
            ("acquire", tr("Volver a descargar o importar")),
            ("clip", tr("Volver a recortar")),
            ("transcribe", tr("Volver a transcribir")),
            ("translate", tr("Volver a traducir")),
            ("speakers", tr("Volver a identificar hablantes")),
            ("captures", tr("Volver a buscar capturas")),
            ("analysis", tr("Volver a analizar (resumen, informe, guía)")),
            ("video", tr("Volver a generar el vídeo")),
        ):
            act = menu.addAction(label)
            self._redo_actions[stage] = act
            act.triggered.connect(lambda _=False, st=stage: self.job and self.redo_requested.emit(self.job.id, st))
        self.redo_btn.setMenu(menu)
        self.redo_btn.setToolTip(tr("Repite una etapa aunque ya esté hecha (el resto se reutiliza)"))
        self.files_btn = QToolButton()
        self.files_btn.setText(tr("Archivos generados"))
        self.files_btn.setToolTip(tr("Abre directamente uno de los archivos de resultados"))
        self.files_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.files_btn.setStyleSheet(self.redo_btn.styleSheet())
        self.files_menu = QMenu(self.files_btn)
        self.files_menu.aboutToShow.connect(self._fill_files_menu)
        self.files_btn.setMenu(self.files_menu)
        self.folder_btn = QPushButton(tr("Abrir carpeta"))
        self.folder_btn.clicked.connect(lambda: self.job and open_path(self.job.outputs_dir))
        self.remove_btn = QPushButton(tr("Quitar de la lista"))
        self.remove_btn.setProperty("kind", "flat")
        self.remove_btn.clicked.connect(lambda: self.job and self.remove_requested.emit(self.job.id))
        self.remove_btn.setToolTip(tr("Mueve el trabajo a la papelera del espacio de trabajo (recuperable)"))
        hl.addSpacing(4)
        hl.addWidget(flow_row(self.run_btn, self.cancel_btn, self.options_btn, self.redo_btn, self.files_btn,
                              self.folder_btn, self.remove_btn))
        hl.addSpacing(6)
        self.stages = StageStrip()
        hl.addWidget(self.stages)
        # La cabecera (título, botones y etapas) queda fija: solo se desplaza lo de debajo.
        # Antes iba dentro del área desplazable y, con el editor alto, los botones y la
        # pestaña de archivos quedaban fuera de la vista.
        outer = QWidget()
        ol = QVBoxLayout(outer)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(0)
        ol.addWidget(header)

        # Actividad: progreso + vista previa en directo + error
        activity = QWidget()
        al = QVBoxLayout(activity)
        al.setContentsMargins(20, 10, 20, 2)
        al.setSpacing(8)
        prow = QHBoxLayout()
        self.progress_text = QLabel()
        self.progress_text.setObjectName("Muted")
        self.elapsed = QLabel()
        self.elapsed.setObjectName("Faint")
        self.progress_text.setWordWrap(True)
        prow.addWidget(self.progress_text, 1)
        prow.addWidget(self.elapsed)
        al.addLayout(prow)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        al.addWidget(self.bar)
        self.preview = LivePreview()
        al.addWidget(self.preview)
        self.error_box = QFrame()
        self.error_box.setStyleSheet(
            f"QFrame {{ background:{C['error_soft']}; border:1px solid #E5B9B5; border-radius:8px; }}"
            "QLabel { background: transparent; border: none; }"
        )
        eb = QVBoxLayout(self.error_box)
        eb.setContentsMargins(14, 10, 14, 10)
        self.error_msg = QLabel()
        self.error_msg.setWordWrap(True)
        self.error_msg.setStyleSheet(f"color:{C['error']}; font-weight:600;")
        self.error_hint = QLabel()
        self.error_hint.setWordWrap(True)
        self.error_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        show_log = QPushButton(tr("Ver detalle técnico"))
        show_log.setProperty("kind", "flat")
        show_log.clicked.connect(lambda: self.tabs.setCurrentIndex(2))
        eb.addWidget(self.error_msg)
        eb.addWidget(self.error_hint)
        eb.addWidget(show_log, 0, Qt.AlignmentFlag.AlignLeft)
        al.addWidget(self.error_box)
        dl.addWidget(activity)

        # Pestañas
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setMinimumWidth(420)  # el mínimo de cada pestaña no debe imponerse a la ventana
        self.editor = SegmentEditor()
        self.editor.regenerate_requested.connect(lambda: self.job and self.run_requested.emit(self.job.id))
        self.editor.trim_requested.connect(lambda a, b: self.job and self.trim_requested.emit(self.job.id, a, b))
        self.tabs.addTab(self.editor, tr("Editor"))
        self.review = ReportReview()
        self.review.apply_requested.connect(lambda: self.job and self.run_requested.emit(self.job.id))
        self.editor.frame_requested.connect(self._capture_frame)
        self.review_index = self.tabs.addTab(self.review, tr("Informe"))

        files = QWidget()
        fl = QVBoxLayout(files)
        fl.setContentsMargins(16, 12, 16, 12)
        self.files = QListWidget()
        self.files.setAlternatingRowColors(True)
        self.files.itemDoubleClicked.connect(self._open_item)
        fl.addWidget(self.files, 1)
        frow = QHBoxLayout()
        fhint = QLabel(tr("Doble clic para abrir un archivo con la aplicación predeterminada de Windows."))
        fhint.setObjectName("Muted")
        frow.addWidget(fhint, 1)
        open_btn = QPushButton(tr("Abrir"))
        open_btn.clicked.connect(lambda: self.files.currentItem() and self._open_item(self.files.currentItem()))
        frow.addWidget(open_btn)
        fl.addLayout(frow)
        self.tabs.addTab(files, tr("Archivos"))

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(mono_font(9))
        self.log_view.setMaximumBlockCount(5000)
        lw = QWidget()
        ll = QVBoxLayout(lw)
        ll.setContentsMargins(16, 12, 16, 12)
        ll.addWidget(self.log_view)
        self.tabs.addTab(lw, tr("Registro"))

        self.info_form = QFormLayout()
        self.info_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        iw = QWidget()
        iw.setLayout(self.info_form)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(iw)
        self.tabs.addTab(scroll, tr("Detalles"))
        dl.addWidget(self.tabs, 1)
        detail.setMinimumHeight(420)  # por debajo, el panel se desplaza en lugar de comprimirse
        self.detail_scroll = scrollable(detail)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        ol.addWidget(self.detail_scroll, 1)
        self.stack.addWidget(outer)

    # ------------------------------------------------------------------
    # Adaptación al tamaño
    # ------------------------------------------------------------------
    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        # Ventanas estrechas: sin póster. Ventanas bajas: sin vista previa en directo
        # (los segmentos siguen apareciendo en la tabla del Editor).
        self.poster.setVisible(self.width() >= 880)
        self.compact = self.height() < 620
        self._sync_activity()
        self._elide_title()

    def _elide_title(self) -> None:
        """Título en un máximo de dos líneas; el completo queda en la información emergente."""
        text = self._full_title
        if not text:
            self.title.setText("")
            return
        fm = self.title.fontMetrics()
        width = max(120, self.title.width())
        if fm.horizontalAdvance(text) <= width * 2 - fm.averageCharWidth() * 4:
            self.title.setText(text)
        else:
            self.title.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, int(width * 2 - fm.averageCharWidth() * 6)))

    def _sync_activity(self) -> None:
        busy = getattr(self, "_busy", False)
        is_book = self.job is not None and self.job.is_book  # libros: no hay transcripción que mostrar
        self.preview.setVisible(busy and not getattr(self, "compact", False) and not is_book)

    # ------------------------------------------------------------------
    @staticmethod
    def _review_stamp(job: Job):
        """Cambia cuando hay un análisis o capturas nuevos (para recargar la pestaña Informe)."""
        files = [job.work_dir / "analysis" / "report.json", job.work_dir / "captures" / "captures.json"]
        return tuple(f.stat().st_mtime if f.exists() else 0 for f in files)

    def _capture_frame(self, at: float) -> None:
        job = self.job
        if job is None:
            return
        dur = job.work_duration()
        if at < 0 or (dur and at > dur + 0.05):
            QMessageBox.information(self, tr("Capturar fotograma"),
                                    tr("Ese instante queda fuera del tramo recortado de este trabajo."))
            return
        from PySide6.QtWidgets import QApplication

        from mis.engines.ffmpeg import FFmpegTools

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            from mis.core.config import Settings

            tools = FFmpegTools.from_settings(self.settings or Settings())
            self.review.add_frame(tools, min(at, max(0.0, dur - 0.05)) if dur else at)
        except Exception as exc:  # noqa: BLE001 - sin trazas al usuario
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, tr("Capturar fotograma"), tr("No se ha podido capturar la imagen.\n{v}", v = getattr(exc, 'message', exc)))
            return
        QApplication.restoreOverrideCursor()
        o = job.options
        if not (o.doc_report or o.doc_guide or o.captures):
            QMessageBox.information(self, tr("Capturar fotograma"),
                                    tr("Captura guardada. Para que salga en un documento, activa «Informe con capturas» "
                                    "o «Capturas como imágenes» en Opciones…"))
        else:
            self.progress_text.setText(tr("Captura añadida: revísala en la pestaña Informe y pulsa «Actualizar documentos»."))

    def release_media(self, job_id: str | None = None) -> None:
        """Cierra el vídeo del reproductor si pertenece a ``job_id`` (o siempre, si es None)."""
        if job_id is None or (self.job is not None and self.job.id == job_id):
            self.editor.player.release()

    def set_job(self, job: Job | None, active: bool = False) -> None:
        changed = (self.job is None) != (job is None) or (job and self.job and job.id != self.job.id)
        self.job = job
        if job is None:
            self.stack.setCurrentIndex(0)
            return
        self.stack.setCurrentIndex(1)
        if changed:
            self._started_at = None
            self.preview.clear(self._preview_caption(job))
            self.bar.setRange(0, 1000)
            self.bar.setValue(1000 if job.status == JobStatus.COMPLETED.value else 0)
            self.progress_text.setText("")
            self.elapsed.setText("")
            self._load_log(job)
            self.editor.set_job(job, force=True)
            self.review.set_job(job, force=True)
        else:
            if job.status != JobStatus.RUNNING.value:
                self.editor.set_job(job)
                self.review.set_job(job, force=job.status == JobStatus.COMPLETED.value
                                    and self._review_stamp(job) != getattr(self, "_last_review_stamp", None))
        self._last_review_stamp = self._review_stamp(job)
        o = job.options
        book = job.is_book
        self.tabs.setTabVisible(self.review_index, not book and not o.media_only
                                and (o.wants_analysis or o.wants_captures))
        editor_index = self.tabs.indexOf(self.editor)
        self.tabs.setTabVisible(editor_index, not book)  # un libro no tiene subtítulos que editar
        if book and self.tabs.currentIndex() in (editor_index, self.review_index):
            self.tabs.setCurrentIndex(self.review_index + 1)  # Archivos
        self.editor.frame_btn.setVisible(not book and not o.media_only and job.has_video_stream())
        self.refresh(active)

    def refresh(self, active: bool = False) -> None:
        job = self.job
        if not job:
            return
        self._full_title = job.title
        self.title.setToolTip(job.title)
        self._elide_title()
        self.subtitle.setText(describe_source(job))
        self.poster.setPixmap(job_thumbnail(job, 176, 99, 10))
        status = job.status
        running = status == JobStatus.RUNNING.value
        text = STATUS_LABELS[JobStatus(status)]
        if running and job.current_stage:
            text = STAGE_ACTIVITY[Stage(job.current_stage)]
        self.pill.set_status(status, text)
        self.stages.set_job(job)
        self.cancel_btn.setVisible(active)
        self.run_btn.setVisible(not active)
        self.remove_btn.setEnabled(not active)
        self.options_btn.setEnabled(not active)
        self.redo_btn.setEnabled(not active and status != JobStatus.PENDING.value)
        self.run_btn.setText({
            JobStatus.PENDING.value: tr("Procesar"),
            JobStatus.COMPLETED.value: tr("Actualizar resultados"),
            JobStatus.ERROR.value: tr("Reintentar"),
            JobStatus.CANCELLED.value: tr("Reanudar"),
            JobStatus.INTERRUPTED.value: tr("Reanudar"),
        }.get(status, tr("Procesar")))
        self.run_btn.setToolTip(tr("Las etapas ya completadas se reutilizan; solo se repite lo necesario."))
        self.folder_btn.setEnabled(bool(job.dir and job.outputs_dir.exists()))
        n_out = len(job.outputs)
        self.files_btn.setEnabled(n_out > 0)
        self.files_btn.setText(tr("Archivos generados ({v})", v=n_out) if n_out else tr("Archivos generados"))
        busy = active or running
        # Barra y vista previa solo mientras hay actividad: el amarillo indica «ahora».
        self._busy = busy
        self.bar.setVisible(busy)
        self.elapsed.setVisible(busy)
        self._sync_activity()
        err = job.error or {}
        self.error_box.setVisible(status == JobStatus.ERROR.value and bool(err))
        if err:
            stage = err.get("stage")
            prefix = f"{STAGE_LABELS[Stage(stage)]}: " if stage else ""
            self.error_msg.setText(prefix + err.get("message", ""))
            self.error_hint.setText(err.get("hint", ""))
        if not active and not running:
            self.bar.setRange(0, 1000)
            if status == JobStatus.COMPLETED.value:
                self.bar.setValue(1000)
                n = len(job.outputs)
                self.progress_text.setText(tr("Completado · {n} archivo{v} de resultados", n = n, v = 's' if n != 1 else ''))
            elif status == JobStatus.QUEUED.value:
                self.progress_text.setText(tr("En cola, esperando a que termine el trabajo en curso"))
            elif status in (JobStatus.CANCELLED.value, JobStatus.INTERRUPTED.value):
                self.progress_text.setText(tr("Detenido. Al reanudar se reutilizará lo ya procesado."))
            elif status == JobStatus.PENDING.value:
                self.progress_text.setText(tr("Listo para procesar"))
            elif status == JobStatus.ERROR.value:
                self.progress_text.setText(tr("Se detuvo por un error"))
        if status == JobStatus.QUEUED.value:
            self.progress_text.setText(tr("En cola, esperando a que termine el trabajo en curso"))
        self._fill_files()
        self._fill_info()

    def _preview_caption(self, job: Job) -> str:
        if job.status == JobStatus.RUNNING.value:
            return tr("Transcripción en directo")
        return tr("Vista previa de la transcripción en directo")

    def on_started(self) -> None:
        self._started_at = time.monotonic()
        self._eta.reset(None)
        self.preview.clear(tr("Transcripción en directo"))

    def on_progress(self, fraction: float, text: str) -> None:
        if fraction < 0:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(fraction * 1000))
        stage = self.job.current_stage if self.job else None
        prior = None
        if stage == "transcribe" and self.job is not None:
            prior = eta.expected_transcription(self.job.options.whisper_model, self.job.work_duration(),
                                               self._whisper_backend())
        remaining = self._eta.update(stage, None if fraction < 0 else fraction, prior_total=prior)
        hint = eta.format_remaining(remaining)
        self.progress_text.setText(text + (tr(" · {hint}", hint = hint) if hint else ""))
        self._tick()

    def _refresh_redo_menu(self) -> None:
        if not self.job:
            return
        visible = {st.value for st in self.job.visible_stages()}
        for stage, act in self._redo_actions.items():
            act.setVisible(stage in visible or stage == "acquire")

    def _whisper_backend(self) -> str | None:
        if self.settings is None or self.job is None:
            return None
        try:
            from mis.engines.fastwhisper import select_engine

            return select_engine(self.settings, self.job.options.whisper_model).backend
        except Exception:  # sin motor configurado: no hay estimación previa
            return None

    def _tick(self) -> None:
        if self._started_at is not None:
            secs = time.monotonic() - self._started_at
            self.elapsed.setText(tr("Tiempo transcurrido {v}", v = format_clock(secs)))

    def on_segment(self, start: float, end: float, text: str) -> None:
        self.preview.push(start, text)
        self.editor.append_live(start, end, text)

    def on_log(self, message: str) -> None:
        self.log_view.appendPlainText(message)

    def on_finished(self, ok: bool) -> None:
        if self.job:
            self.editor.set_job(self.job, force=not self.editor.has_unsaved())
        self.preview.set_caption(tr("Último fragmento transcrito") if self.preview.lines else tr("Vista previa de la transcripción en directo"))

    # ------------------------------------------------------------------
    def _load_log(self, job: Job) -> None:
        self.log_view.clear()
        p = job.path("job.log") if job.dir else None
        if p and p.exists():
            text = p.read_text(encoding="utf-8", errors="replace")
            self.log_view.setPlainText(text[-200_000:])
            self.log_view.moveCursor(self.log_view.textCursor().MoveOperation.End)

    def _fill_files(self) -> None:
        job = self.job
        self.files.clear()
        if not job:
            return
        if not job.outputs:
            item = QListWidgetItem(tr("Todavía no hay resultados."))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.files.addItem(item)
            return
        order = {"srt": 1, "vtt": 2, "txt": 3, "json": 4}
        video_variants = ("plain", "soft", "burned")
        doc_order = {"doc-report": 0, "doc-guide": 1, "doc-summary": 2, "doc-transcript": 3, "captures": 4}

        def rank(o):
            if o.variant in video_variants:
                return (0, 0, "")
            if o.variant in doc_order:
                return (1, doc_order[o.variant], (o.language or "") + o.kind)
            return (2, order.get(o.kind, 9), o.language or "")

        for o in sorted(job.outputs, key=rank):
            p = job.path(o.path)
            exists = p.exists()
            if exists and p.is_dir():
                size = tr("{v} imágenes", v = sum(1 for _ in p.glob('*.jpg')))
            else:
                size = tr("{v:.1f} MB", v = p.stat().st_size / 1e6) if exists and p.stat().st_size > 1e6 else (
                    tr("{v:.0f} KB", v = p.stat().st_size / 1e3) if exists else tr("no encontrado"))
            item = QListWidgetItem(f"{o.label}\n{p.name}  ·  {size}")
            item.setData(Qt.ItemDataRole.UserRole, str(p))
            item.setToolTip(str(p))
            if not exists:
                item.setForeground(Qt.GlobalColor.gray)
            self.files.addItem(item)

    def _fill_files_menu(self) -> None:
        menu = self.files_menu
        menu.clear()
        job = self.job
        outs = [o for o in (job.outputs if job else []) if job.path(o.path).exists()]
        for o in outs:
            p = job.path(o.path)
            act = menu.addAction(o.label)
            act.setToolTip(str(p))
            act.triggered.connect(lambda _=False, path=p: open_path(path))
        if not outs:
            act = menu.addAction(tr("Todavía no hay resultados."))
            act.setEnabled(False)
        menu.addSeparator()
        folder = menu.addAction(tr("Abrir carpeta"))
        folder.setEnabled(bool(job and job.dir and job.outputs_dir.exists()))
        folder.triggered.connect(lambda: self.job and open_path(self.job.outputs_dir))

    def _open_item(self, item: QListWidgetItem) -> None:
        p = item.data(Qt.ItemDataRole.UserRole)
        if p and Path(p).exists():
            open_path(Path(p))

    def _fill_info(self) -> None:
        job = self.job
        form = self.info_form
        while form.rowCount():
            form.removeRow(0)
        if not job:
            return
        o = job.options

        def add(label: str, value) -> None:
            if value in (None, "", [], {}):
                return
            lab = QLabel(str(value))
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(f"{label}:", lab)

        add(tr("Origen"), job.source)
        if job.is_book:
            info = job.source_info
            add(tr("Título"), info.get("title"))
            add(tr("Autor"), info.get("author"))
            add(tr("Idioma original"), languages.name(o.source_language or info.get("language")))
            add(tr("Tamaño"), f"{info.get('words', 0):,} palabras · {info.get('units', 0):,} párrafos y títulos".replace(",", ".")
                if info.get("words") else None)
            add(tr("Traducir a"), ", ".join(languages.name(t) for t in o.target_languages))
            by = (job.engines.get("translation") or {}).get("by_language") or {}
            add(tr("Traductor"), "; ".join(f"{languages.name(k)}: {v}" for k, v in by.items()))
            add(tr("Glosario del trabajo"), o.glossary)
            add(tr("Carpeta del trabajo"), job.dir)
            add(tr("Creado"), job.created_at.replace("T", " "))
            return
        add(tr("Archivo de trabajo"), job.media_file())
        add(tr("Carpeta del trabajo"), job.dir)
        add(tr("Creado"), job.created_at.replace("T", " "))
        add(tr("Idioma del audio"), languages.name(o.source_language) if o.source_language else tr("Detección automática")
            + (f" → {languages.name(job.detected_language)}" if job.detected_language else ""))
        add(tr("Modelo Whisper"), tr("No se usa") if (o.subtitle_path or job.source_kind == "subtitles" or o.media_only)
            else o.whisper_model)
        add(tr("Subtítulos importados"), o.subtitle_path)
        if not o.media_only:
            add(tr("Traducir a"), ", ".join(languages.name(t) for t in o.target_languages) or tr("Sin traducción"))
            add(tr("Archivos de texto"), ", ".join(f.upper() for f in o.formats))
        if o.media_only:
            add(tr("Tipo"), tr("Solo vídeo o audio"))
        else:
            names = {"plain": tr("sin subtítulos"), "soft": tr("pistas seleccionables"), "burn": tr("incrustados")}
            add(tr("Vídeos"), ", ".join(names[v] for v in o.video_outputs if v in names) or tr("No"))
        add(tr("Formato"), o.output_format.upper())
        if not o.media_only:
            doc_names = [n for flag, n in ((o.doc_transcript, tr("transcripción")), (o.doc_summary, tr("resumen")),
                                           (o.doc_report, tr("informe con capturas")), (o.doc_guide, tr("guía paso a paso")))
                         if flag]
            if doc_names:
                fmts = tr(" y ").join({"docx": "Word", "pdf": "PDF"}[f] for f in o.doc_formats if f in ("docx", "pdf"))
                add(tr("Documentos"), ", ".join(doc_names) + f" ({fmts}" + ("" if o.doc_timestamps else tr(", sin minutos")) + ")")
            if o.captures:
                add(tr("Capturas"), tr("Guardadas como imágenes"))
        if o.trimmed:
            add(tr("Recorte"), f"{format_clock(o.trim_start or 0)} – "
                f"{format_clock(o.trim_end) if o.trim_end is not None else tr('final')}"
                f" · {'exacto' if o.trim_exact else tr('rápido')}")
        if job.source_kind == SourceKind.URL.value:
            add(tr("Calidad"), tr(QUALITY_LABELS.get(o.download_quality, o.download_quality)))
        info = job.source_info
        add(tr("Códecs"), " / ".join(str(x) for x in (info.get("video_codec"), info.get("audio_codec")) if x))
        if job.engines:
            add(tr("Motores"), json.dumps(job.engines, ensure_ascii=False, indent=1)[:1500])
        add(tr("Versión de la aplicación"), job.app_version)
