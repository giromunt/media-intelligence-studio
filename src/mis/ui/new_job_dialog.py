"""Diálogo para crear uno o varios trabajos con las mismas opciones (o editar uno)."""

from __future__ import annotations
from mis.i18n import tr

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QPlainTextEdit,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from mis.core import languages
from mis.core.config import Settings
from mis.core.errors import DownloadError
from mis.engines.downloader import QUALITY_LABELS, site_name, validate_url
from mis.engines.ffmpeg import FORMATS
from mis.engines.transcriber import MODEL_HINTS, WHISPER_MODELS
from mis.jobs.model import AUDIO_FORMATS, VIDEO_FORMATS, JobOptions, SourceKind
from mis.jobs.store import MEDIA_EXTENSIONS, SUBTITLE_EXTENSIONS, classify_path
from mis.subtitles.formats import format_clock_precise, parse_clock_input
from mis.ui.layout import FlowLayout, cap_to_screen, fit_to_screen, flow_row, scrollable, scrollbar_width
from mis.ui.theme import C

TARGET_CHOICES = ["es", "ca", "en", "fr", "de", "it", "pt"]

MEDIA_FILTER = (
    tr("Vídeo y audio (") + " ".join(f"*{e}" for e in sorted(MEDIA_EXTENSIONS)) + tr(");;"
    "Subtítulos (*.srt *.vtt);;Libros (*.epub);;Todos los archivos (*)")
)

MODE_TEXT = {
    "subtitles": (tr("Subtítulos y transcripción"), tr("Transcribe, traduce y subtitula")),
    "media": (tr("Solo vídeo o audio"), tr("Descarga, convierte o recorta, sin subtítulos")),
}


def _hfw(w: QWidget) -> None:
    sp = w.sizePolicy()
    sp.setHeightForWidth(True)
    w.setSizePolicy(sp)


BOOK_FILTER = tr("Libros (*.epub);;Todos los archivos (*)")


def start_dir(settings=None) -> str:
    """Carpeta inicial del selector: la última usada o, si no, Descargas (nunca la del programa)."""
    from pathlib import Path

    last = getattr(settings, "last_import_dir", "") if settings is not None else ""
    for cand in (last, Path.home() / "Downloads", Path.home()):
        if cand and Path(cand).is_dir():
            return str(cand)
    return ""


def pick_media_files(parent, settings=None, books: bool = False) -> list[str]:
    from pathlib import Path

    title = tr("Elegir libros EPUB") if books else tr("Elegir vídeos, audios, subtítulos o libros EPUB")
    files, _ = QFileDialog.getOpenFileNames(parent, title, start_dir(settings), BOOK_FILTER if books else MEDIA_FILTER)
    if files and settings is not None:
        settings.last_import_dir = str(Path(files[0]).parent)
    return files


class NewJobDialog(QDialog):
    def __init__(self, settings: Settings, sources: list[str] | None = None, parent=None,
                 edit_job=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.edit_job = edit_job
        self.setWindowTitle(tr("Nuevo trabajo") if edit_job is None else tr("Opciones del trabajo"))
        self.setMinimumWidth(560)
        self.result_sources: list[tuple[SourceKind, str]] = []
        self.result_options: JobOptions | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 12)
        outer.setSpacing(10)
        self.content = QWidget()
        root = QVBoxLayout(self.content)
        root.setContentsMargins(16, 16, 16, 4)
        root.setSpacing(12)
        outer.addWidget(scrollable(self.content), 1)

        # --- Modo ------------------------------------------------------------
        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)
        self.mode_group = QButtonGroup(self)
        self.mode_buttons: dict[str, QPushButton] = {}
        for key, (title, desc) in MODE_TEXT.items():
            b = QPushButton(tr("{title}\n{desc}", title = title, desc = desc))
            b.setMinimumWidth(240)
            b.setCheckable(True)
            b.setMinimumHeight(64)
            b.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 8px 14px; min-height: 46px; border-radius: 10px; background:{C['surface']};"
                f" border:1px solid {C['line']}; color:{C['muted']}; }}"
                f"QPushButton:checked {{ border:2px solid {C['primary']}; color:{C['ink']}; background:{C['primary_soft']}; }}"
            )
            self.mode_group.addButton(b)
            self.mode_buttons[key] = b
            b.toggled.connect(self._refresh_mode)
            mode_row.addWidget(b, 1)
        root.addLayout(mode_row)

        # --- Fuentes ---------------------------------------------------------
        src_box = QGroupBox(tr("Qué quieres procesar"))
        sl = QVBoxLayout(src_box)
        url_row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(tr("Pega un enlace de YouTube o X y pulsa Intro"))
        self.url_edit.returnPressed.connect(self._add_url)
        self.add_url_btn = QPushButton(tr("Añadir enlace"))
        self.add_url_btn.clicked.connect(self._add_url)
        self.add_files_btn = QPushButton(tr("Elegir archivos…"))
        self.add_files_btn.clicked.connect(self._add_files)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.add_url_btn)
        url_row.addWidget(self.add_files_btn)
        sl.addLayout(url_row)
        self.sources = QListWidget()
        self.sources.setMaximumHeight(96)
        self.sources.setAlternatingRowColors(True)
        sl.addWidget(self.sources)
        rm_row = QHBoxLayout()
        self.src_hint = QLabel()
        self.src_hint.setObjectName("Muted")
        self.src_hint.setWordWrap(True)
        self.rm_btn = QPushButton(tr("Quitar seleccionado"))
        self.rm_btn.setProperty("kind", "flat")
        self.rm_btn.clicked.connect(self._remove_selected)
        rm_row.addWidget(self.src_hint, 1)
        rm_row.addWidget(self.rm_btn)
        sl.addLayout(rm_row)
        self.subs_row = QWidget()
        sub_row = FlowLayout(self.subs_row, 0, 8, 6)
        self.use_subs = QCheckBox(tr("Usar subtítulos existentes (VTT/SRT) en lugar de transcribir"))
        self.subs_path = QLineEdit()
        self.subs_path.setPlaceholderText(tr("Archivo VTT o SRT"))
        self.subs_path.setEnabled(False)
        self.subs_btn = QPushButton(tr("Elegir…"))
        self.subs_btn.setEnabled(False)
        self.subs_btn.clicked.connect(self._pick_subs)
        self.use_subs.toggled.connect(self.subs_path.setEnabled)
        self.use_subs.toggled.connect(self.subs_btn.setEnabled)
        self.use_subs.toggled.connect(self.subs_path.setVisible)
        self.use_subs.toggled.connect(self.subs_btn.setVisible)
        self.subs_path.setVisible(False)
        self.subs_btn.setVisible(False)
        self.subs_path.setFixedWidth(300)
        sub_row.addWidget(self.use_subs)
        sub_row.addWidget(self.subs_path)
        sub_row.addWidget(self.subs_btn)
        sl.addWidget(self.subs_row)
        _hfw(self.subs_row)
        root.addWidget(src_box)

        # --- Transcripción y traducción (solo modo subtítulos) ---------------
        self.sub_panel = QWidget()
        mid = QHBoxLayout(self.sub_panel)
        mid.setContentsMargins(0, 0, 0, 0)
        tr_box = QGroupBox(tr("Transcripción"))
        tf = QFormLayout(tr_box)
        self.lang = QComboBox()
        self.lang.addItem(tr("Detectar automáticamente"), None)
        for lang in languages.LANGUAGES:
            self.lang.addItem(lang.name, lang.code)
        lang_hint = QLabel(tr("Indica el idioma si es catalán o castellano: la detección automática los confunde."))
        lang_hint.setObjectName("Muted")
        lang_hint.setWordWrap(True)
        self.model = QComboBox()
        for m in WHISPER_MODELS:
            self.model.addItem(f"{m} — {tr(MODEL_HINTS.get(m, ''))}", m)
        tf.addRow(tr("Idioma del audio"), self.lang)
        tf.addRow("", lang_hint)
        tf.addRow(tr("Modelo Whisper"), self.model)
        self.engine_hint = QLabel()
        self.engine_hint.setObjectName("Faint")
        self.engine_hint.setWordWrap(True)
        tf.addRow("", self.engine_hint)
        self.model.currentIndexChanged.connect(self._refresh_engine)
        mid.addWidget(tr_box, 1)
        tl_box = QGroupBox(tr("Traducir a"))
        tg = QGridLayout(tl_box)
        self.target_checks: dict[str, QCheckBox] = {}
        for i, code in enumerate(TARGET_CHOICES):
            cb = QCheckBox(languages.name(code))
            cb.toggled.connect(self._refresh_burn_choices)
            self.target_checks[code] = cb
            tg.addWidget(cb, i // 2, i % 2)
        note = QLabel(tr("Traducción local con {ollama_model}. No sale nada del equipo.", ollama_model = settings.ollama_model))
        note.setObjectName("Muted")
        note.setWordWrap(True)
        tg.addWidget(note, 4, 0, 1, 2)
        mid.addWidget(tl_box, 1)
        root.addWidget(self.sub_panel)

        # --- Resultados --------------------------------------------------------
        out_box = QGroupBox(tr("Resultados"))
        ol = QVBoxLayout(out_box)
        self.files_row = QWidget()
        fmt_row = FlowLayout(self.files_row, 0, 12, 6)
        fmt_row.addWidget(QLabel(tr("Archivos de texto:")))
        self.fmt_checks: dict[str, QCheckBox] = {}
        for k, label in (("txt", "TXT"), ("srt", "SRT"), ("vtt", "VTT"), ("json", tr("JSON con tiempos"))):
            cb = QCheckBox(label)
            self.fmt_checks[k] = cb
            fmt_row.addWidget(cb)
        _hfw(self.files_row)
        ol.addWidget(self.files_row)

        self.video_row = QWidget()
        vid_row = FlowLayout(self.video_row, 0, 12, 6)
        vid_row.addWidget(QLabel(tr("Vídeos:")))
        self.video_checks: dict[str, QCheckBox] = {}
        for k, label in (("plain", tr("Sin subtítulos")), ("soft", tr("Con pistas seleccionables")), ("burn", tr("Con subtítulos incrustados"))):
            cb = QCheckBox(label)
            cb.toggled.connect(self._refresh_video_hint)
            self.video_checks[k] = cb
            vid_row.addWidget(cb)
        _hfw(self.video_row)
        ol.addWidget(self.video_row)

        opts = QFormLayout()
        self.format = QComboBox()
        self.format.currentIndexChanged.connect(self._refresh_video_hint)
        opts.addRow(tr("Formato"), self.format)
        self.burn_lang = QComboBox()
        self.burn_lang_label = QLabel(tr("Idioma incrustado"))
        opts.addRow(self.burn_lang_label, self.burn_lang)
        self.quality = QComboBox()
        for k, v in QUALITY_LABELS.items():
            self.quality.addItem(tr(v), k)
        self.quality_label = QLabel(tr("Calidad de descarga"))
        opts.addRow(self.quality_label, self.quality)
        ol.addLayout(opts)
        self.video_hint = QLabel()
        self.video_hint.setObjectName("Muted")
        self.video_hint.setWordWrap(True)
        ol.addWidget(self.video_hint)
        root.addWidget(out_box)

        # --- Documentos e informes (cada uno opcional) -------------------------
        self.docs_box = QGroupBox(tr("Documentos e informes"))
        dl = QVBoxLayout(self.docs_box)
        dl.setSpacing(6)
        intro = QLabel(tr("Marca solo lo que necesites; cada documento es independiente. "
                       "Todo se genera en este equipo con Ollama, sin enviar nada fuera."))
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        dl.addWidget(intro)
        self.doc_checks: dict[str, QCheckBox] = {}
        doc_items = (
            ("doc_transcript", tr("Transcripción completa"), tr("el texto íntegro en párrafos, sin IA")),
            ("doc_summary", tr("Resumen"), tr("resumen ejecutivo, puntos clave y citas con su minuto")),
            ("doc_report", tr("Informe con capturas"), tr("lo que se dijo junto a las diapositivas y gráficos")),
            ("doc_guide", tr("Guía paso a paso"), tr("para tutoriales y demostraciones de programas")),
            ("captures", tr("Capturas como imágenes"), tr("un JPG por cada diapositiva o pantalla distinta")),
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        for row, (key, title, desc) in enumerate(doc_items):
            cb = QCheckBox(title)
            cb.toggled.connect(self._refresh_docs)
            self.doc_checks[key] = cb
            d = QLabel(desc)
            d.setObjectName("Faint")
            d.setWordWrap(True)
            grid.addWidget(cb, row, 0)
            grid.addWidget(d, row, 1)
        grid.setColumnStretch(1, 1)
        dl.addLayout(grid)
        self.doc_options = QWidget()
        dol = QVBoxLayout(self.doc_options)
        dol.setContentsMargins(0, 4, 0, 0)
        dol.setSpacing(6)
        self.doc_translations = QCheckBox(tr("Incluir también la transcripción de cada traducción"))
        self.describe_caps = QCheckBox(tr("Describir las capturas con IA (lee textos y cifras de cada imagen; más lento)"))
        dol.addWidget(self.doc_translations)
        dol.addWidget(self.describe_caps)
        self.docx_cb = QCheckBox(tr("Word"))
        self.pdf_cb = QCheckBox("PDF")
        self.doc_ts = QCheckBox(tr("Mostrar los minutos"))
        self.doc_lang = QComboBox()
        for code in TARGET_CHOICES:
            self.doc_lang.addItem(languages.name(code), code)
        self.doc_lang_label = QLabel(tr("Idioma del resumen"))
        dol.addWidget(flow_row(QLabel(tr("Formato:")), self.docx_cb, self.pdf_cb, self.doc_ts, hspacing=12))
        dol.addWidget(flow_row(self.doc_lang_label, self.doc_lang, hspacing=8))
        self.doc_hint = QLabel()
        self.doc_hint.setObjectName("Muted")
        self.doc_hint.setWordWrap(True)
        dol.addWidget(self.doc_hint)
        dl.addWidget(self.doc_options)
        root.addWidget(self.docs_box)

        # --- Hablantes y vocabulario -------------------------------------------
        self.voices_box = QGroupBox(tr("Hablantes y vocabulario"))
        vl = QVBoxLayout(self.voices_box)
        vl.setSpacing(6)
        self.speakers_cb = QCheckBox(tr("Identificar quién habla"))
        self.speakers_cb.setToolTip(tr("Añade «Hablante 1/2…» (o los nombres que pongas) al TXT, al Word y, si quieres, "
                                    "a los subtítulos. Se hace en este equipo."))
        self.num_speakers = QComboBox()
        self.num_speakers.addItem(tr("Número automático"), 0)
        for n in range(2, 9):
            self.num_speakers.addItem(tr("{n} personas", n = n), n)
        self.speaker_subs = QCheckBox(tr("Poner el nombre en los subtítulos"))
        self.speakers_cb.toggled.connect(self._refresh_voices)
        vl.addWidget(flow_row(self.speakers_cb, self.num_speakers, self.speaker_subs, hspacing=10))
        self.speakers_hint = QLabel()
        self.speakers_hint.setObjectName("Faint")
        self.speakers_hint.setWordWrap(True)
        vl.addWidget(self.speakers_hint)
        self.vocabulary = QLineEdit()
        self.vocabulary.setPlaceholderText(tr("Nombres y términos, separados por comas (p. ej. Talarico, NIIF, Innovamat)"))
        self.vocabulary.setToolTip(tr("Ayuda a Whisper a escribir bien nombres propios, siglas y tecnicismos."))
        vl.addWidget(self.vocabulary)
        self.glossary = QPlainTextEdit()
        self.glossary.setPlaceholderText(tr("Glosario de traducción de este trabajo, uno por línea: término = traducción\n"
                                         "(se suma al glosario general de Ajustes)"))
        self.glossary.setFixedHeight(64)
        vl.addWidget(self.glossary)
        root.addWidget(self.voices_box)

        # --- Recorte -----------------------------------------------------------
        trim_box = QGroupBox(tr("Recorte"))
        trl = QVBoxLayout(trim_box)
        self.trim = QCheckBox(tr("Quedarme solo con un tramo"))
        self.trim.toggled.connect(self._refresh_trim)
        self.trim_from = QLineEdit()
        self.trim_from.setPlaceholderText("inicio")
        self.trim_from.setMaximumWidth(110)
        self.trim_to = QLineEdit()
        self.trim_to.setPlaceholderText("final")
        self.trim_to.setMaximumWidth(110)
        trl.addWidget(self.trim)
        self.trim_details = QWidget()
        td = QVBoxLayout(self.trim_details)
        td.setContentsMargins(24, 0, 0, 0)
        td.setSpacing(6)
        td.addWidget(flow_row(QLabel(tr("Desde")), self.trim_from, QLabel(tr("hasta")), self.trim_to, hspacing=8))
        self.cut_exact = QRadioButton(tr("Corte exacto (recodifica el tramo)"))
        self.cut_fast = QRadioButton(tr("Corte rápido (sin recodificar; puede empezar unos segundos antes)"))
        self.cut_group = QButtonGroup(self)
        self.cut_group.addButton(self.cut_exact)
        self.cut_group.addButton(self.cut_fast)
        td.addWidget(self.cut_exact)
        td.addWidget(self.cut_fast)
        self.section_dl = QCheckBox(tr("Con enlaces, descargar solo ese tramo (mucho más rápido en vídeos largos)"))
        td.addWidget(self.section_dl)
        self.trim_hint = QLabel(tr("Tiempos como 1:23, 01:02:03 o en segundos. Deja «hasta» vacío para llegar al final."))
        self.trim_hint.setObjectName("Muted")
        self.trim_hint.setWordWrap(True)
        td.addWidget(self.trim_hint)
        trl.addWidget(self.trim_details)
        later = QLabel(tr("También puedes marcar el tramo después, viendo el vídeo, en la pestaña Editor."))
        later.setObjectName("Faint")
        later.setWordWrap(True)
        self.trim_later_hint = later
        trl.addWidget(later)
        root.addWidget(trim_box)

        # --- Botones -----------------------------------------------------------
        btns = QHBoxLayout()
        btns.setContentsMargins(16, 0, 16, 0)
        btns.addStretch(1)
        cancel = QPushButton(tr("Cancelar"))
        cancel.clicked.connect(self.reject)
        self.ok_btn = QPushButton(tr("Añadir a la cola"))
        self.ok_btn.setProperty("kind", "primary")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(self.ok_btn)
        outer.addLayout(btns)

        if edit_job is not None:
            self._setup_edit(edit_job)
        else:
            self._apply_last(settings.last_options or {})
            for s in sources or []:
                self._add_source(s)
            self._refresh()
        self._fit()

    def _fit(self) -> None:
        """Tamaño inicial según el contenido, sin superar la pantalla (hay barra de desplazamiento)."""
        self.content.adjustSize()
        hint = self.content.sizeHint()
        cap_to_screen(self)
        fit_to_screen(self, max(800, hint.width() + scrollbar_width(self) + 8), hint.height() + 70)

    # ------------------------------------------------------------------
    def mode(self) -> str:
        return "media" if self.mode_buttons["media"].isChecked() else "subtitles"

    def _setup_edit(self, job) -> None:
        """Modo edición: la fuente es fija; se cambian idiomas, modelo, salidas y recorte."""
        for w in (self.url_edit, self.add_url_btn, self.add_files_btn, self.rm_btn):
            w.setVisible(False)
        item = QListWidgetItem(job.title)
        item.setToolTip(job.source)
        item.setData(Qt.ItemDataRole.UserRole, (job.source_kind, job.source))
        self.sources.addItem(item)
        self.sources.setMaximumHeight(40)
        self._apply_last(job.options.to_dict())
        if job.options.subtitle_path:
            self.use_subs.setChecked(True)
            self.subs_path.setText(job.options.subtitle_path)
        self._refresh()
        self.src_hint.setText(tr("Al guardar se volverá a procesar: solo se repetirán las etapas afectadas por los cambios."))
        self.ok_btn.setText(tr("Guardar y procesar"))

    def _apply_last(self, d: dict) -> None:
        opts = JobOptions.from_dict(d) if d else JobOptions(whisper_model=self.settings.whisper_model)
        self.mode_buttons["media" if opts.media_only else "subtitles"].setChecked(True)
        self.lang.setCurrentIndex(max(0, self.lang.findData(opts.source_language)))
        self.model.setCurrentIndex(max(0, self.model.findData(opts.whisper_model or self.settings.whisper_model)))
        for code, cb in self.target_checks.items():
            cb.setChecked(code in opts.target_languages)
        for k, cb in self.fmt_checks.items():
            cb.setChecked(k in opts.formats)
        for k, cb in self.video_checks.items():
            cb.setChecked(k in opts.video_outputs)
        self._fill_formats(opts.output_format)
        self.quality.setCurrentIndex(max(0, self.quality.findData(opts.download_quality or self.settings.download_quality)))
        self._refresh_burn_choices()
        if opts.burn_language:
            self.burn_lang.setCurrentIndex(max(0, self.burn_lang.findData(opts.burn_language)))
        editing = self.edit_job is not None  # el recorte no se arrastra de un trabajo a otro
        self.trim.setChecked(opts.trimmed and editing)
        self.trim_from.setText(format_clock_precise(opts.trim_start) if editing and opts.trim_start is not None else "")
        self.trim_to.setText(format_clock_precise(opts.trim_end) if editing and opts.trim_end is not None else "")
        (self.cut_exact if opts.trim_exact else self.cut_fast).setChecked(True)
        self.section_dl.setChecked(opts.section_download)
        self._refresh_trim()
        for key, cb in self.doc_checks.items():
            cb.setChecked(bool(getattr(opts, key)))
        self.doc_translations.setChecked(opts.doc_transcript_translations)
        self.describe_caps.setChecked(opts.describe_captures)
        self.docx_cb.setChecked("docx" in opts.doc_formats)
        self.pdf_cb.setChecked("pdf" in opts.doc_formats)
        self.doc_ts.setChecked(opts.doc_timestamps)
        self.doc_lang.setCurrentIndex(max(0, self.doc_lang.findData(opts.doc_language)))
        self._refresh_docs()
        self._refresh_engine()
        self.speakers_cb.setChecked(opts.speakers)
        self.num_speakers.setCurrentIndex(max(0, self.num_speakers.findData(opts.num_speakers)))
        self.speaker_subs.setChecked(opts.speaker_in_subtitles)
        self.vocabulary.setText(opts.vocabulary)
        self.glossary.setPlainText(opts.glossary)
        self._refresh_voices()

    def _fill_formats(self, current: str) -> None:
        current = current or self.format.currentData() or "mp4"
        self.format.blockSignals(True)
        self.format.clear()
        allowed = list(VIDEO_FORMATS) + (list(AUDIO_FORMATS) if self.mode() == "media" else [])
        for k in allowed:
            self.format.addItem(tr(FORMATS[k].label), k)
        self.format.setCurrentIndex(max(0, self.format.findData(current)))
        self.format.blockSignals(False)

    def _add_source(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if text.lower().startswith(("http://", "https://")):
            try:
                url = validate_url(text)
            except DownloadError as exc:
                QMessageBox.warning(self, tr("Enlace no válido"), tr("{message}\n{hint}", message = exc.message, hint = exc.hint))
                return
            site = site_name(url)
            item = QListWidgetItem(f"{site or tr('Web')} · {url}")
            item.setData(Qt.ItemDataRole.UserRole, (SourceKind.URL.value, url))
            if not site:
                item.setToolTip(tr("Sitio no probado: yt-dlp lo intentará, pero la compatibilidad no está garantizada."))
        else:
            p = Path(text)
            kind = classify_path(p)
            if kind is None:
                QMessageBox.warning(self, tr("Formato no admitido"), tr("No se reconoce el tipo de archivo:\n{name}", name = p.name))
                return
            if kind == SourceKind.BOOK:
                QMessageBox.information(self, tr("Libro EPUB"), tr("Los libros se traducen aparte: cierra esta ventana y "
                                        "usa «Importar archivos…» o arrastra el EPUB a la ventana principal."))
                return
            prefix = tr("Subtítulos") if kind == SourceKind.SUBTITLES else tr("Archivo")
            item = QListWidgetItem(f"{prefix} · {p.name}")
            item.setToolTip(str(p))
            item.setData(Qt.ItemDataRole.UserRole, (kind.value, str(p)))
        for i in range(self.sources.count()):
            if self.sources.item(i).data(Qt.ItemDataRole.UserRole) == item.data(Qt.ItemDataRole.UserRole):
                return
        self.sources.addItem(item)
        self._refresh()

    def _add_url(self) -> None:
        self._add_source(self.url_edit.text())
        self.url_edit.clear()

    def _add_files(self) -> None:
        for f in pick_media_files(self):
            self._add_source(f)

    def _remove_selected(self) -> None:
        for item in self.sources.selectedItems():
            self.sources.takeItem(self.sources.row(item))
        self._refresh()

    def _pick_subs(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, tr("Elegir subtítulos"), "", tr("Subtítulos (*.srt *.vtt)"))
        if f:
            self.subs_path.setText(f)

    def _items(self) -> list[tuple[str, str]]:
        return [self.sources.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.sources.count())]

    # ------------------------------------------------------------------
    def _refresh_mode(self) -> None:
        if not hasattr(self, "format"):
            return
        media = self.mode() == "media"
        self.sub_panel.setVisible(not media)
        self.files_row.setVisible(not media)
        self.video_row.setVisible(not media)
        self.subs_row.setVisible(not media)
        self.docs_box.setVisible(not media)
        self.voices_box.setVisible(not media)
        self._fill_formats(self.format.currentData())
        self._refresh()
        self._refresh_video_hint()

    def _refresh(self) -> None:
        if not hasattr(self, "quality"):
            return
        items = self._items()
        n = len(items)
        has_url = any(k == SourceKind.URL.value for k, _ in items)
        media = [i for i in items if i[0] != SourceKind.SUBTITLES.value]
        self.quality.setVisible(has_url)
        self.quality_label.setVisible(has_url)
        self.section_dl.setVisible(has_url)
        single_media = len(media) == 1 and n == 1
        self.use_subs.setEnabled(single_media)
        if not single_media:
            self.use_subs.setChecked(False)
        if n == 0:
            self.src_hint.setText(tr("Añade al menos un enlace o archivo. También puedes arrastrarlos a la ventana principal."))
        elif n == 1:
            self.src_hint.setText(tr("Se creará un trabajo."))
        else:
            self.src_hint.setText(tr("Se crearán {n} trabajos con las mismas opciones; se procesarán uno detrás de otro.", n = n))
        self.ok_btn.setEnabled(n > 0)
        if self.edit_job is None:
            self.ok_btn.setText(tr("Añadir a la cola") if n <= 1 else tr("Añadir {n} trabajos a la cola", n = n))

    def _refresh_engine(self) -> None:
        if not hasattr(self, "engine_hint"):
            return
        from mis.engines import fastwhisper

        model = self.model.currentData() or self.settings.whisper_model
        try:
            eng = fastwhisper.select_engine(self.settings, model)
        except Exception as exc:  # sin motor: se informa, el trabajo mostrará el error con solución
            self.engine_hint.setText(getattr(exc, "message", "Whisper no está disponible."))
            return
        if eng.backend == "faster-whisper":
            self.engine_hint.setText(tr("Motor rápido (faster-whisper): unas 3–4 veces más rápido en CPU."))
        elif fastwhisper.package_available():
            self.engine_hint.setText(tr("Motor Whisper normal. Para transcribir unas 3–4 veces más rápido, "
                                     "descarga el modelo rápido en Ajustes › Whisper."))
        else:
            self.engine_hint.setText(tr("Motor Whisper normal."))

    def _refresh_voices(self) -> None:
        if not hasattr(self, "speakers_hint"):
            return
        from mis.engines import speakers

        on = self.speakers_cb.isChecked()
        self.num_speakers.setEnabled(on)
        self.speaker_subs.setEnabled(on)
        if on and not speakers.models_ready():
            self.speakers_hint.setText(tr("Antes hay que descargar los modelos (unos {DOWNLOAD_MB} MB): " "Ajustes › Hablantes.", DOWNLOAD_MB = speakers.DOWNLOAD_MB))
            self.speakers_hint.setVisible(True)
        elif on:
            self.speakers_hint.setText(tr("Indicar el número de personas da mejores resultados. "
                                       "Podrás poner nombres y corregir frases en el Editor."))
            self.speakers_hint.setVisible(True)
        else:
            self.speakers_hint.setVisible(False)

    def _refresh_docs(self) -> None:
        if not hasattr(self, "doc_hint"):
            return
        on = {k for k, cb in self.doc_checks.items() if cb.isChecked()}
        docs_on = bool(on - {"captures"})
        ai = bool(on & {"doc_summary", "doc_report", "doc_guide"})
        caps = bool(on & {"doc_report", "doc_guide", "captures"})
        self.doc_options.setVisible(bool(on))
        self.doc_translations.setVisible("doc_transcript" in on)
        self.describe_caps.setVisible(bool(on & {"doc_report", "doc_guide"}))
        for w in (self.docx_cb, self.pdf_cb, self.doc_ts):
            w.setEnabled(docs_on)
        self.doc_lang.setVisible(ai)
        self.doc_lang_label.setVisible(ai)
        model = self.settings.resolved_analysis_model()
        texts = []
        if ai:
            texts.append(tr("Resumen e informe con {model}: un vídeo de una hora puede tardar 10–30 min en CPU. " "Las citas y cifras se comprueban contra la transcripción.", model = model))
        if caps:
            texts.append(tr("Las capturas se toman cuando cambia la imagen (diapositivas, gráficos, pantallas); "
                         "las repetidas se descartan."))
        if "doc_guide" in on:
            texts.append(tr("La guía solo se crea si el vídeo explica pasos concretos."))
        self.doc_hint.setText(" ".join(texts))
        self.doc_hint.setVisible(bool(texts))

    def _doc_formats(self) -> list[str]:
        return [f for f, cb in (("docx", self.docx_cb), ("pdf", self.pdf_cb)) if cb.isChecked()]

    def _refresh_trim(self) -> None:
        on = self.trim.isChecked()
        self.trim_details.setVisible(on)
        self.trim_later_hint.setVisible(not on)
        if on:
            self.trim_from.setFocus()

    def _refresh_burn_choices(self) -> None:
        current = self.burn_lang.currentData()
        self.burn_lang.clear()
        self.burn_lang.addItem(tr("Primer idioma traducido (o el original)"), "")
        for code, cb in self.target_checks.items():
            if cb.isChecked():
                self.burn_lang.addItem(languages.name(code), code)
        self.burn_lang.addItem(tr("Original"), "original")
        self.burn_lang.setCurrentIndex(max(0, self.burn_lang.findData(current)))

    def _video_outputs(self) -> list[str]:
        return [k for k, cb in self.video_checks.items() if cb.isChecked()]

    def _refresh_video_hint(self) -> None:
        if not hasattr(self, "video_hint"):
            return
        media = self.mode() == "media"
        outs = ["plain"] if media else self._video_outputs()
        burn = "burn" in outs
        self.burn_lang.setVisible(burn and not media)
        self.burn_lang_label.setVisible(burn and not media)
        fmt = self.format.currentData() or "mp4"
        texts = []
        if FORMATS[fmt].audio_only:
            texts.append(tr("Se extrae solo el audio."))
        elif media:
            texts.append(tr("El vídeo se copia sin recodificar siempre que el formato lo admita (sin pérdida y rápido)."))
        if not media:
            if not outs:
                texts.append(tr("Solo se generarán archivos de subtítulos y texto."))
            if "plain" in outs:
                texts.append(tr("«Sin subtítulos»: el vídeo tal cual, en el formato elegido."))
            if "soft" in outs:
                texts.append(tr("«Pistas seleccionables»: cada idioma es una pista que se activa en el reproductor; no se recodifica."))
            if burn:
                texts.append(tr("«Incrustados»: el texto queda grabado en la imagen; exige recodificar y tarda más."))
        if fmt == "webm" and outs:
            texts.append(tr("WebM recodifica a VP9 si el original no lo es: puede ser lento."))
        self.video_hint.setText(" ".join(texts))

    def _accept(self) -> None:
        items = self._items()
        if not items:
            return
        media_mode = self.mode() == "media"
        if media_mode and any(k == SourceKind.SUBTITLES.value for k, _ in items):
            QMessageBox.warning(self, tr("Solo vídeo o audio"), tr("Un archivo de subtítulos no tiene vídeo que descargar o convertir. "
                                "Quítalo o elige «Subtítulos y transcripción»."))
            return
        subs = ""
        if not media_mode and self.use_subs.isChecked():
            subs = self.subs_path.text().strip()
            if not subs or Path(subs).suffix.lower() not in SUBTITLE_EXTENSIONS or not Path(subs).is_file():
                QMessageBox.warning(self, tr("Subtítulos"), tr("Elige un archivo VTT o SRT existente."))
                return
        formats = [k for k, cb in self.fmt_checks.items() if cb.isChecked()]
        outs = self._video_outputs()
        docs = {k: cb.isChecked() and not media_mode for k, cb in self.doc_checks.items()}
        doc_formats = self._doc_formats()
        wants_docs = any(v for k, v in docs.items() if k != "captures")
        if wants_docs and not doc_formats:
            QMessageBox.warning(self, tr("Documentos"), tr("Elige Word, PDF o ambos para los documentos."))
            return
        if not media_mode and not formats and not outs and not any(docs.values()):
            QMessageBox.warning(self, tr("Resultados"),
                                tr("Elige al menos un archivo de texto, un tipo de vídeo o un documento."))
            return
        t_start = t_end = None
        if self.trim.isChecked():
            try:
                t_start = parse_clock_input(self.trim_from.text())
                t_end = parse_clock_input(self.trim_to.text())
            except ValueError as exc:
                QMessageBox.warning(self, tr("Recorte"), tr("{exc}\nEscribe, por ejemplo, 1:23 o 01:02:03.", exc = exc))
                return
            if t_start is not None and t_end is not None and t_end - t_start < 0.5:
                QMessageBox.warning(self, tr("Recorte"), tr("El final debe ser al menos medio segundo posterior al inicio."))
                return
            if t_start == 0:
                t_start = None
        self.result_options = JobOptions(
            mode="media" if media_mode else "subtitles",
            source_language=self.lang.currentData(),
            whisper_model=self.model.currentData(),
            target_languages=[k for k, cb in self.target_checks.items() if cb.isChecked()],
            formats=formats,
            video_outputs=outs,
            output_format=self.format.currentData() or "mp4",
            burn_language=self.burn_lang.currentData() or "",
            download_quality=self.quality.currentData(),
            subtitle_path=subs,
            trim_start=t_start,
            trim_end=t_end,
            trim_exact=self.cut_exact.isChecked(),
            section_download=self.section_dl.isChecked(),
            doc_transcript=docs["doc_transcript"],
            doc_transcript_translations=self.doc_translations.isChecked(),
            doc_summary=docs["doc_summary"],
            doc_report=docs["doc_report"],
            doc_guide=docs["doc_guide"],
            captures=docs["captures"],
            describe_captures=self.describe_caps.isChecked(),
            doc_formats=doc_formats or ["docx"],
            doc_timestamps=self.doc_ts.isChecked(),
            doc_language=self.doc_lang.currentData() or "es",
            speakers=self.speakers_cb.isChecked() and not media_mode,
            num_speakers=int(self.num_speakers.currentData() or 0),
            speaker_in_subtitles=self.speaker_subs.isChecked(),
            vocabulary=self.vocabulary.text().strip(),
            glossary=self.glossary.toPlainText().strip(),
        )
        self.result_sources = [(SourceKind(k), v) for k, v in items]
        self.accept()
