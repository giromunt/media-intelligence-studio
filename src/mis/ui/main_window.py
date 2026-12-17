"""Ventana principal."""

from __future__ import annotations
from mis.i18n import tr

import logging
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QSize, Qt, QThread, QTimer
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mis import APP_NAME, __version__
from mis.core.config import Settings, save_settings
from mis.engines import diagnostics as diag
from mis.jobs.model import STAGE_ACTIVITY, STATUS_LABELS, Job, JobStatus, SourceKind, Stage
from mis.jobs.queue import JobQueue
from mis.jobs.store import JobStore, classify_path
from mis.ui.home_page import MODULES, HomePage
from mis.ui.diagnostics_dialog import DiagnosticsDialog, DiagnosticsRunner
from mis.ui.job_view import JobView
from mis.ui.new_job_dialog import NewJobDialog, pick_media_files
from mis.ui.settings_dialog import SettingsDialog
from mis.ui.theme import C, logo_pixmap
from mis.ui.widgets import JobRow

log = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, store: JobStore | None = None, queue: JobQueue | None = None,
                 run_diagnostics: bool = True, start_module: str | None = None) -> None:
        super().__init__()
        self.settings = settings
        self.store = store or JobStore(settings.resolved_workspace())
        self.queue = queue or JobQueue(self.store, lambda: self.settings)
        self.jobs: dict[str, Job] = {}
        self.rows: dict[str, tuple[QListWidgetItem, JobRow]] = {}
        self.live: dict[str, tuple[float, str]] = {}
        self.checks: list = []
        self.restart_requested = False  # cerrar para volver a abrir (cambio de idioma)
        self.module: str | None = None  # None = pantalla de inicio; «media» o «books»

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(780, 520)
        self.setAcceptDrops(True)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_topbar())

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(1)
        split.setChildrenCollapsible(False)
        self.main_split = split
        split.addWidget(self._build_sidebar())
        self.view = JobView()
        self.view.settings = self.settings
        self.view.run_requested.connect(self.run_job)
        self.view.cancel_requested.connect(self.cancel_job)
        self.view.remove_requested.connect(self.remove_job)
        self.view.show_new_job.connect(self.new_for_module)
        self.view.options_requested.connect(self.edit_job_options)
        self.view.redo_requested.connect(self.redo_stage)
        self.view.trim_requested.connect(self.apply_trim)
        self.view.editor.set_settings(self.settings)
        split.addWidget(self.view)
        split.setStretchFactor(1, 1)
        split.setSizes([310, 1010])
        self._user_side = False
        split.splitterMoved.connect(lambda *_: setattr(self, "_user_side", True))
        self.home = HomePage()
        self.home.chosen.connect(self.set_module)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.home)
        self.pages.addWidget(split)
        self.podcasts = None  # módulo de podcasts: se crea al entrar (o al abrir, si hay cola pendiente)
        root.addWidget(self.pages, 1)
        self.setCentralWidget(central)

        self.status_label = QLabel()
        self.statusBar().addWidget(self.status_label, 1)
        self.statusBar().addPermanentWidget(QLabel(tr("v{version__} · procesamiento local", version__ = __version__)))

        # Señales de la cola
        q = self.queue
        q.job_changed.connect(self.on_job_changed)
        q.progress.connect(self.on_progress)
        q.log.connect(self.on_log)
        q.segment.connect(self.on_segment)
        q.started.connect(self.on_started)
        q.finished.connect(self.on_finished)
        q.queue_changed.connect(self._update_status)

        act = QAction(tr("Nuevo trabajo"), self)
        act.setShortcut(QKeySequence.StandardKey.New)
        act.triggered.connect(self.new_for_module)
        self.addAction(act)
        paste = QAction(tr("Pegar enlace"), self)
        paste.setShortcut(QKeySequence("Ctrl+L"))
        paste.triggered.connect(lambda: self.url_bar.setFocus())
        self.addAction(paste)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)

        self._place_window(settings.window_geometry)
        self.set_module(start_module)

        try:  # episodios de podcast que quedaron a medias: se reanudan sin entrar en el módulo
            from mis.podcasts import indexer

            if indexer.library_path(self.settings).is_file():
                self._ensure_podcasts()
        except Exception:  # noqa: BLE001 - el módulo de podcasts nunca impide abrir la aplicación
            log.exception("No se ha podido abrir la biblioteca de podcasts")
        recovered = self.store.recover_interrupted()
        self.reload_jobs()
        if recovered and settings.resume_queue_on_start:
            for job in recovered:
                self.queue.enqueue(job.id)
            self.status_label.setText(
                tr("Reanudando {v} trabajo{v2} que quedaron pendientes al cerrar.", v = len(recovered), v2 = 's' if len(recovered) > 1 else '')
            )
        elif recovered:
            self.status_label.setText(
                tr("{v} trabajo(s) quedaron interrumpidos al cerrar. Pulsa «Reanudar» para continuar.", v = len(recovered))
            )
        self.diag_runner = DiagnosticsRunner()
        self.diag_runner.done.connect(self._on_diagnostics)
        if run_diagnostics:
            self.diag_runner.run(self.settings)
            if self.settings.check_updates_on_start:
                QTimer.singleShot(4000, self._auto_check_updates)

    def _auto_check_updates(self) -> None:
        """Comprobación opcional al abrir (Ajustes › General); un fallo no molesta al usuario."""
        from mis.core import updates
        from mis.ui.settings_dialog import _Task

        result = {}

        def work(_tok, _prog):
            result["rel"] = updates.check(updates.get_token())

        def done(ok, _msg):
            rel = result.get("rel")
            if ok and rel is not None and rel.newer:
                self.status_label.setText(tr("Hay una versión nueva ({version}): Ajustes › General › " "Buscar actualizaciones.", version = rel.version))

        self._update_task = _Task(work, self)
        self._update_task.done.connect(done)
        self._update_task.start()

    # ------------------------------------------------------------------
    # Construcción
    # ------------------------------------------------------------------
    def _build_topbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("TopBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(10)
        logo = QPushButton()
        logo.setProperty("kind", "logo")
        logo.setIcon(QIcon(logo_pixmap(34)))
        logo.setIconSize(QSize(34, 34))
        logo.setFixedSize(38, 38)
        logo.setCursor(Qt.CursorShape.PointingHandCursor)
        logo.setToolTip(tr("Inicio: elegir entre vídeos y libros"))
        logo.setAccessibleName(tr("Inicio"))
        logo.clicked.connect(lambda: self.set_module(None))
        self.home_btn = logo
        lay.addWidget(logo)
        self.brand = QWidget()
        brand = QVBoxLayout(self.brand)
        brand.setContentsMargins(0, 0, 12, 0)
        brand.setSpacing(0)
        title = QLabel(tr("Media Intelligence Studio"))
        title.setObjectName("AppTitle")
        self.brand_sub = QLabel(tr("Transcribe, traduce, subtitula y resume en local"))
        self.brand_sub.setObjectName("AppSub")
        brand.addWidget(title)
        brand.addWidget(self.brand_sub)
        lay.addWidget(self.brand)
        self.tabs: dict[str, QPushButton] = {}
        for module, label in (("media", tr("Vídeos")), ("books", tr("Libros")), ("podcasts", tr("Podcasts"))):
            tab = QPushButton(label)
            tab.setProperty("kind", "tab")
            tab.setCheckable(True)
            tab.setToolTip(MODULES[module][0])
            tab.clicked.connect(lambda _=False, m=module: self.set_module(m))
            tab.setMinimumWidth(60)
            self.tabs[module] = tab
            lay.addWidget(tab)
        lay.addSpacing(6)
        self.url_bar = QLineEdit()
        self.url_bar.setObjectName("UrlBar")
        self.url_bar.setPlaceholderText(tr("Pega un enlace de YouTube o X y pulsa Intro"))
        self.url_bar.setToolTip(tr("También puedes arrastrar vídeos, audios o subtítulos a la ventana (Ctrl+L para ir aquí)"))
        self.url_bar.setClearButtonEnabled(True)
        self.url_bar.setMinimumWidth(160)
        self.url_bar.returnPressed.connect(self._submit_url)
        lay.addWidget(self.url_bar, 1)
        self.bar_spacer = QWidget()  # ocupa el sitio de la barra de enlaces fuera del módulo de vídeos
        self.bar_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.bar_spacer.setStyleSheet("background: transparent;")
        lay.addWidget(self.bar_spacer, 1)
        files = QPushButton(tr("Importar archivos…"))
        files.setToolTip(tr("Elegir vídeos, audios o subtítulos de este ordenador"))
        files.clicked.connect(self._import_files)
        self.import_btn = files
        lay.addWidget(files)
        new = QPushButton(tr("Nuevo trabajo"))
        new.setToolTip(tr("Nuevo trabajo (Ctrl+N)"))
        new.setProperty("kind", "primary")
        new.clicked.connect(self.new_for_module)
        lay.addWidget(new)
        lay.addSpacing(10)
        # Pausa global: congela lo que se está procesando (vídeos y podcasts) para usar el PC
        self.pause_btn = QPushButton(tr("Pausar"))
        self.pause_btn.setToolTip(tr("Congela la transcripción en curso para usar el PC. Al reanudar sigue "
                                     "exactamente donde estaba."))
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.pause_btn.setVisible(False)
        lay.addWidget(self.pause_btn)
        self.diag_btn = QPushButton(tr("Comprobando…"))
        self.diag_btn.setToolTip(tr("Estado de FFmpeg, yt-dlp, Whisper y Ollama"))
        self.diag_btn.clicked.connect(self.show_diagnostics)
        lay.addWidget(self.diag_btn)
        settings = QPushButton(tr("Ajustes"))
        settings.clicked.connect(self.show_settings)
        lay.addWidget(settings)
        self.new_btn = new
        # Mínimos explícitos: con las fuentes y el escalado de Windows, el mínimo calculado
        # a partir de los textos superaba el ancho de una pantalla de 1280 px. Los textos se
        # acortan en resizeEvent cuando la ventana es estrecha.
        for b, m in ((files, 80), (new, 90), (self.diag_btn, 80), (settings, 70)):
            b.setMinimumWidth(m)
        self.brand.setMinimumWidth(0)
        bar.setMinimumWidth(560)
        return bar

    # ------------------------------------------------------------------
    # Tamaño y posición
    # ------------------------------------------------------------------
    def _place_window(self, saved: str) -> None:
        """Restaura la posición guardada solo si sigue cabiendo en una pantalla actual."""
        from mis.ui.layout import available_geometry, fit_to_screen

        if saved:
            try:
                self.restoreGeometry(QByteArray.fromBase64(saved.encode()))
                geo = self.frameGeometry()
                avail = available_geometry(self)
                visible = geo.intersected(avail)
                if visible.width() >= 300 and visible.height() >= 200 and geo.height() <= avail.height() + 40:
                    return
            except Exception:
                pass
        fit_to_screen(self, 1360, 860)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        w = self.width()
        # Barra superior compacta en ventanas estrechas.
        self.brand_sub.setVisible(w >= 1280)
        self.brand.setVisible(w >= 1080)
        self.import_btn.setText(tr("Importar archivos…") if w >= 980 else tr("Importar…"))
        self._label_new_btn()
        if not getattr(self, "_user_side", True):
            side = max(230, min(330, int(w * 0.24)))
            self.main_split.setSizes([side, max(400, w - side)])

    # ------------------------------------------------------------------
    # Módulos: vídeos y audio / libros
    # ------------------------------------------------------------------
    def _label_new_btn(self) -> None:
        if self.module == "books":
            self.new_btn.setText(tr("Traducir un libro…") if self.width() >= 900 else tr("Traducir…"))
            self.new_btn.setToolTip(tr("Elegir un libro EPUB y traducirlo (Ctrl+N)"))
        else:
            self.new_btn.setText(tr("Nuevo trabajo") if self.width() >= 900 else tr("Nuevo"))
            self.new_btn.setToolTip(tr("Nuevo trabajo (Ctrl+N)"))

    def set_module(self, module: str | None) -> None:
        """Cambia de módulo (``None`` = pantalla de inicio). La cola sigue trabajando en cualquiera."""
        if module not in (None, "media", "books", "podcasts"):
            module = None
        if module != self.module and self.view.job is not None and self.view.editor.has_unsaved():
            if not self.view.editor.save():
                return
        self.module = module
        media = module == "media"
        pods = module == "podcasts"
        if pods:
            self._ensure_podcasts()
        self.url_bar.setVisible(media)
        self.import_btn.setVisible(media)
        self.bar_spacer.setVisible(not media)
        self.new_btn.setVisible(module is not None and not pods)
        self._label_new_btn()
        for name, tab in self.tabs.items():
            tab.setChecked(name == module)
        self.view.set_empty_mode(module)
        self.pages.setCurrentIndex(0 if module is None else 2 if pods else 1)
        self.setWindowTitle(APP_NAME if module is None else f"{MODULES[module][0]} · {APP_NAME}")
        self.reload_jobs()
        if module is None:
            self.home.cards["media"].setFocus()
        elif pods:
            self.podcasts.url.setFocus() if not self.podcasts.lib.podcasts() else self.podcasts.query.setFocus()

    def _ensure_podcasts(self):
        if self.podcasts is None:
            from mis.ui.podcasts_page import PodcastsPage

            self.podcasts = PodcastsPage(lambda: self.settings, other_busy=self.queue.busy)
            self.podcasts.counts_changed.connect(self._update_home)
            self.podcasts.notify.connect(lambda m: self.status_label.setText(tr("Podcasts · {v}", v=m)))
            self.pages.addWidget(self.podcasts)
        return self.podcasts

    def _in_module(self, job: Job) -> bool:
        return self.module is None or job.is_book == (self.module == "books")

    def _update_home(self) -> None:
        counts = {"media": [0, 0], "books": [0, 0]}
        for job in self.jobs.values():
            c = counts["books" if job.is_book else "media"]
            c[0] += 1
            if job.status in (JobStatus.RUNNING.value, JobStatus.QUEUED.value):
                c[1] += 1
        if self.podcasts is not None:
            counts["podcasts"] = list(self.podcasts.counts())
        self.home.set_counts({k: (v[0], v[1]) for k, v in counts.items()})

    def new_for_module(self) -> None:
        """«Nuevo» según el módulo: diálogo de trabajo (vídeos) o elegir un EPUB (libros)."""
        if self.module == "podcasts":
            self.podcasts.url.setFocus()
            return
        if self.module == "books":
            files = pick_media_files(self, self.settings, books=True)
            if files:
                self._save_settings()
                self.new_job(files)
        else:
            self.new_job()

    def _build_sidebar(self) -> QWidget:
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setMinimumWidth(230)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.side_title = QLabel(tr("Trabajos"))
        self.side_title.setObjectName("SidebarTitle")
        lay.addWidget(self.side_title)
        self.list = QListWidget()
        self.list.setObjectName("JobList")
        self.list.setSpacing(0)
        self.list.setStyleSheet(
            f"QListWidget::item {{ border-bottom: 1px solid {C['line']}; }}"
            f"QListWidget::item:selected {{ background: {C['surface']}; border-left: 3px solid {C['primary']}; }}"
            f"QListWidget::item:hover:!selected {{ background: #EEF1F4; }}"
        )
        self.list.currentItemChanged.connect(self._on_select)
        lay.addWidget(self.list, 1)
        return side

    # ------------------------------------------------------------------
    # Lista de trabajos
    # ------------------------------------------------------------------
    def reload_jobs(self, select: str | None = None) -> None:
        current = select or self.current_id()
        self.jobs = {j.id: j for j in self.store.list()}
        self.list.clear()
        self.rows.clear()
        for job in self.jobs.values():
            if not self._in_module(job):
                continue
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, job.id)
            row = JobRow()
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
            self.rows[job.id] = (item, row)
            self._render_row(job)
        if self.module is None:  # pantalla de inicio: no se abre ningún trabajo (ni su vídeo)
            self.list.setCurrentRow(-1)
            self.view.release_media()
            self.view.set_job(None)
        elif current and current in self.rows:
            self.list.setCurrentItem(self.rows[current][0])
        elif self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.view.set_job(None)
        self._update_home()
        self._update_status()

    def _render_row(self, job: Job) -> None:
        if job.id not in self.rows:
            return
        item, row = self.rows[job.id]
        status = job.status
        text = STATUS_LABELS[JobStatus(status)]
        frac, detail = None, ""
        if status == JobStatus.RUNNING.value:
            if job.current_stage:
                text = STAGE_ACTIVITY[Stage(job.current_stage)]
            frac, detail = self.live.get(job.id, (None, ""))
            if frac is not None and frac >= 0:
                detail = f"{int(frac * 100)} %"
            else:
                detail = ""
        elif status == JobStatus.ERROR.value:
            detail = (job.error or {}).get("message", "")
        elif status == JobStatus.COMPLETED.value:
            n = len(job.outputs)
            detail = tr("{n} archivo{v}", n = n, v = 's' if n != 1 else '')
        else:
            kind = {"url": tr("Enlace"), "file": tr("Archivo"), "subtitles": tr("Subtítulos")}.get(job.source_kind, "")
            detail = kind
        row.update_from(job, text, detail, frac)
        item.setSizeHint(row.sizeHint().expandedTo(row.minimumSizeHint()))

    def current_id(self) -> str | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _on_select(self, item, _prev=None) -> None:
        if not item:
            self.view.set_job(None)
            return
        job = self.jobs.get(item.data(Qt.ItemDataRole.UserRole))
        self.view.set_job(job, self.queue.is_active(job.id) if job else False)
        if job and job.id in self.live and job.status == JobStatus.RUNNING.value:
            frac, text = self.live[job.id]
            self.view.on_progress(-1 if frac is None else frac, text)

    # ------------------------------------------------------------------
    # Altas de trabajos
    # ------------------------------------------------------------------
    def _submit_url(self) -> None:
        text = self.url_bar.text().strip()
        if text:
            self.new_job([text])
            self.url_bar.clear()

    def _import_files(self) -> None:
        files = pick_media_files(self, self.settings)
        if files:
            self._save_settings()
            self.new_job(files)

    def new_book_job(self, books: list[str]) -> None:
        """Traducir libros EPUB: diálogo propio (idioma y glosario) y un trabajo por libro."""
        from mis.ui.book_dialog import BookDialog

        dlg = BookDialog(self.settings, books, self)
        if dlg.exec() != BookDialog.DialogCode.Accepted or not dlg.result_options:
            return
        last = None
        for src in dlg.valid_books():
            try:
                job = self.store.create(SourceKind.BOOK, src, dlg.result_options, Path(src).stem)
            except OSError as exc:
                QMessageBox.critical(self, tr("No se puede crear el trabajo"),
                                     tr("No se puede escribir en la carpeta de trabajo.\n{exc}\n\nElige otra en Ajustes.", exc = exc))
                return
            last = job.id
            self.queue.enqueue(job.id)
        self._show_created(last, "books")

    def _show_created(self, job_id: str | None, module: str) -> None:
        if job_id and self.module != module:
            self.set_module(module)
        self.reload_jobs(select=job_id)

    def new_job(self, sources: list[str] | None = None) -> None:
        books = [s for s in (sources or []) if not s.lower().startswith("http")
                 and classify_path(Path(s)) == SourceKind.BOOK]
        if books:
            self.new_book_job(books)
            sources = [s for s in sources if s not in books]
            if not sources:
                return
        dlg = NewJobDialog(self.settings, sources, self)
        if dlg.exec() != NewJobDialog.DialogCode.Accepted or not dlg.result_options:
            return
        self.settings.last_options = dlg.result_options.to_dict()
        self._save_settings()
        last = None
        for kind, src in dlg.result_sources:
            title = src if kind == SourceKind.URL else Path(src).stem
            try:
                job = self.store.create(kind, src, dlg.result_options, title)
            except OSError as exc:
                QMessageBox.critical(self, tr("No se puede crear el trabajo"),
                                     tr("No se puede escribir en la carpeta de trabajo.\n{exc}\n\nElige otra en Ajustes.", exc = exc))
                return
            last = job.id
            self.queue.enqueue(job.id)
        self._show_created(last, "media")

    # ------------------------------------------------------------------
    # Acciones
    # ------------------------------------------------------------------
    def run_job(self, job_id: str) -> None:
        if self.view.job and self.view.job.id == job_id and self.view.editor.has_unsaved():
            if not self.view.editor.save():
                return
        self.queue.enqueue(job_id)

    def edit_job_options(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if not job or self.queue.is_active(job_id):
            return
        if job.is_book:
            from mis.ui.book_dialog import BookDialog

            dlg = BookDialog(self.settings, parent=self, edit_job=job)
        else:
            dlg = NewJobDialog(self.settings, parent=self, edit_job=job)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result_options:
            return
        job = self.store.load(job_id)
        job.options = dlg.result_options
        job.save()
        self.queue.enqueue(job_id)

    def apply_trim(self, job_id: str, start, end) -> None:
        if self.queue.is_active(job_id):
            return
        job = self.store.load(job_id)
        if not job.options.media_only and job.stage(Stage.TRANSCRIBE).state == "done":
            r = QMessageBox.question(
                self, tr("Aplicar recorte"),
                tr("Al cambiar el tramo se volverá a transcribir y traducir solo esa parte, y los vídeos y subtítulos "
                "se generarán a partir de ella. Las correcciones actuales no se borran: se guardan como copia (.bak).\n\n"
                "¿Continuar?"),
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        job.options.trim_start = start
        job.options.trim_end = end
        job.save()
        self.queue.enqueue(job_id)

    def redo_stage(self, job_id: str, stage: str) -> None:
        if self.queue.is_active(job_id):
            return
        job = self.store.load(job_id)
        if stage not in job.force_stages:
            job.force_stages.append(stage)
        job.save()
        self.queue.enqueue(job_id)

    def cancel_job(self, job_id: str) -> None:
        self.queue.cancel(job_id)
        self.status_label.setText(tr("Cancelando… se detendrá el proceso en curso."))

    def remove_job(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if not job or self.queue.is_active(job_id):
            return
        ok = QMessageBox.question(
            self, tr("Quitar de la lista"),
            tr("«{title}» se moverá a la carpeta «papelera» del espacio de trabajo, con todos sus resultados.\n" "Los archivos originales que importaste no se tocan.\n\n¿Continuar?", title = job.title),
        )
        if ok != QMessageBox.StandardButton.Yes:
            return
        # El reproductor integrado mantiene abierto el vídeo: hay que soltarlo antes.
        self.view.release_media(job_id)
        error: OSError | None = None
        deadline = time.monotonic() + 4.0
        while True:
            QApplication.processEvents()  # el motor multimedia cierra el archivo de forma asíncrona
            try:
                self.store.move_to_trash(job)
                error = None
                break
            except OSError as exc:
                error = exc
                if time.monotonic() >= deadline:
                    break
                QThread.msleep(150)
        if error is not None:
            from mis.jobs.store import FilesInUseError

            name = getattr(error, "locked_name", None) if isinstance(error, FilesInUseError) else None
            QMessageBox.warning(
                self, tr("No se ha podido quitar"),
                tr("Algún archivo de este trabajo está abierto en otro programa")
                + (f" («{name}»)" if name else "")
                + tr(": un reproductor de vídeo, Word, el visor de PDF o la vista previa del Explorador de archivos.\n\n"
                "Ciérralo y vuelve a intentarlo. No se ha movido ni borrado nada."),
            )
            self.reload_jobs(select=job_id)  # vuelve a cargar el vídeo en el reproductor
            return
        self.reload_jobs()

    def show_settings(self) -> None:
        old_lang = self.settings.ui_language
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            old_ws = self.settings.resolved_workspace()
            self.settings = dlg.settings
            self._save_settings()
            self.view.editor.set_settings(self.settings)
            self.view.settings = self.settings
            self.view.editor._push_cues()
            new_ws = self.settings.resolved_workspace()
            if new_ws != old_ws and not self.queue.busy():
                self.store = JobStore(new_ws)
                self.queue.store = self.store
                self.reload_jobs()
            self.diag_btn.setText(tr("Comprobando…"))
            self.diag_runner.run(self.settings)
            if self.settings.ui_language != old_lang:
                self._offer_restart()

    def _offer_restart(self) -> None:
        """El idioma se carga al arrancar: ofrecer reiniciar ahora (la cola se reanuda sola)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(tr("Idioma de la interfaz"))
        box.setText(tr("El idioma cambiará al volver a abrir la aplicación."))
        now = box.addButton(tr("Reiniciar ahora"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("Más tarde"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is now:
            self.restart_requested = True
            if not self.close():  # el usuario ha preferido no salir
                self.restart_requested = False

    def show_diagnostics(self) -> None:
        dlg = DiagnosticsDialog(self.settings, self)
        dlg.runner.done.connect(self._on_diagnostics)
        dlg.exec()

    def _on_diagnostics(self, checks: list) -> None:
        self.checks = checks
        errors = [c for c in checks if c.status == diag.ERROR]
        warns = [c for c in checks if c.status == diag.WARN]
        if errors:
            self.diag_btn.setText(tr("{v} problema{v2}", v = len(errors), v2 = 's' if len(errors) > 1 else ''))
            self.diag_btn.setStyleSheet("color:#FFB4AE; border-color:#FFB4AE; font-weight:600;")
            self.diag_btn.setToolTip(tr("Falta o falla: ") + ", ".join(c.name for c in errors) + ". Pulsa para ver cómo resolverlo.")
        else:
            self.diag_btn.setText(tr("Herramientas listas") if not warns else tr("Listo · {v} aviso{v2}", v = len(warns), v2 = 's' if len(warns) > 1 else ''))
            self.diag_btn.setStyleSheet("color:#9FE0B8; border-color:rgba(159,224,184,0.6); font-weight:600;")
            self.diag_btn.setToolTip(diag.summary(checks))

    # ------------------------------------------------------------------
    # Eventos de la cola
    # ------------------------------------------------------------------
    def _refresh_job(self, job_id: str) -> Job | None:
        try:
            job = self.store.load(job_id)
        except (OSError, ValueError, KeyError):
            return None
        self.jobs[job_id] = job
        return job

    def on_job_changed(self, job_id: str) -> None:
        job = self._refresh_job(job_id)
        if not job:
            return
        if job_id not in self.rows:
            if self._in_module(job):
                self.reload_jobs()
            else:
                self._update_home()  # trabajo del otro módulo
            return
        self._render_row(job)
        if self.current_id() == job_id:
            self.view.set_job(job, self.queue.is_active(job_id))

    def on_progress(self, job_id: str, fraction: float, text: str) -> None:
        self.live[job_id] = (None if fraction < 0 else fraction, text)
        job = self.jobs.get(job_id)
        if job:
            self._render_row(job)
        if self.current_id() == job_id:
            self.view.on_progress(fraction, text)

    def on_log(self, job_id: str, message: str) -> None:
        if self.current_id() == job_id:
            self.view.on_log(message)

    def on_segment(self, job_id: str, start: float, end: float, text: str) -> None:
        if self.current_id() == job_id:
            self.view.on_segment(start, end, text)

    def on_started(self, job_id: str) -> None:
        self.live[job_id] = (None, tr("Preparando"))
        if self.current_id() == job_id:
            self.view.on_started()

    def on_finished(self, job_id: str, ok: bool) -> None:
        self.live.pop(job_id, None)
        job = self._refresh_job(job_id)
        if job:
            self._render_row(job)
            if self.current_id() == job_id:
                self.view.set_job(job, self.queue.is_active(job_id))
                self.view.on_finished(ok)
            if ok:
                self.status_label.setText(tr("Terminado: {title}", title = job.title))
            elif job.status == JobStatus.ERROR.value:
                self.status_label.setText(tr("Error en «{title}»: {v}", title = job.title, v = (job.error or {}).get('message', '')))

    def _update_status(self) -> None:
        n = len(self.jobs)
        pending = len(self.queue.pending())
        cur = self.queue.current
        parts = [tr("{n} trabajo{v}", n = n, v = 's' if n != 1 else '')]
        if cur:
            parts.append(tr("1 en curso"))
        if pending:
            parts.append(tr("{pending} en cola", pending = pending))
        name = tr("Libros") if self.module == "books" else tr("Trabajos")
        self.side_title.setText(f"{name}  ·  " + ", ".join(parts[1:]) if len(parts) > 1 else name)
        if not cur and not pending and not self.status_label.text():
            self.status_label.setText(tr("Listo"))

    def _tick(self) -> None:
        if self.queue.current and self.current_id() == self.queue.current:
            self.view._tick()
        self._update_pause_btn()

    def _busy_anywhere(self) -> bool:
        return self.queue.busy() or (self.podcasts is not None and self.podcasts.busy())

    def _update_pause_btn(self) -> None:
        from mis.core import pause

        paused = pause.is_paused()
        self.pause_btn.setVisible(paused or self._busy_anywhere())
        self.pause_btn.setText(tr("Reanudar") if paused else tr("Pausar"))
        self.pause_btn.setProperty("kind", "primary" if paused else "")
        self.pause_btn.style().unpolish(self.pause_btn)
        self.pause_btn.style().polish(self.pause_btn)

    def toggle_pause(self) -> None:
        from mis.core import pause

        paused = pause.toggle()
        self.status_label.setText(
            tr("En pausa: lo que se estaba procesando está congelado y no usa CPU. Pulsa «Reanudar» para seguir.")
            if paused else tr("Reanudado."))
        self._update_pause_btn()

    # ------------------------------------------------------------------
    # Arrastrar y soltar
    # ------------------------------------------------------------------
    def dragEnterEvent(self, e) -> None:
        md = e.mimeData()
        if md.hasUrls() or md.hasText():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        md = e.mimeData()
        sources: list[str] = []
        if md.hasUrls():
            for url in md.urls():
                if url.isLocalFile():
                    p = Path(url.toLocalFile())
                    if p.is_file() and classify_path(p):
                        sources.append(str(p))
                elif url.scheme() in ("http", "https"):
                    sources.append(url.toString())
        elif md.hasText() and md.text().strip().startswith("http"):
            sources.append(md.text().strip())
        if sources:
            self.new_job(sources)
        else:
            self.status_label.setText(tr("No se reconoce lo que has soltado: usa vídeos, audios, VTT/SRT, libros EPUB o enlaces."))

    # ------------------------------------------------------------------
    def _save_settings(self) -> None:
        try:
            save_settings(self.settings)
        except OSError:
            log.exception("No se pudieron guardar los ajustes")

    def closeEvent(self, e) -> None:
        if self.view.editor.has_unsaved():
            r = QMessageBox.question(self, tr("Correcciones sin guardar"), tr("Hay correcciones sin guardar. ¿Guardarlas antes de salir?"),
                                     QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                                     | QMessageBox.StandardButton.Cancel)
            if r == QMessageBox.StandardButton.Cancel:
                e.ignore()
                return
            if r == QMessageBox.StandardButton.Save and not self.view.editor.save():
                e.ignore()
                return
        if self.queue.busy() or (self.podcasts is not None and self.podcasts.busy()):
            r = QMessageBox.question(
                self, tr("Hay trabajos en marcha"),
                tr("Si sales ahora se detendrá el trabajo en curso. Podrás reanudarlo al volver a abrir la aplicación "
                "y se reutilizará lo ya procesado.\n\n¿Salir?"),
            )
            if r != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
        self.settings.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
        self._save_settings()
        from mis.core import pause

        pause.resume()  # los procesos congelados deben poder terminar
        self.queue.shutdown()
        if self.podcasts is not None:
            self.podcasts.shutdown()
        e.accept()
