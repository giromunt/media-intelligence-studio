"""Diálogo para crear uno o varios trabajos con las mismas opciones."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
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
from mis.engines.transcriber import MODEL_HINTS, WHISPER_MODELS
from mis.jobs.model import JobOptions, SourceKind
from mis.jobs.store import MEDIA_EXTENSIONS, SUBTITLE_EXTENSIONS, classify_path

TARGET_CHOICES = ["es", "ca", "en", "fr", "de", "it", "pt"]

MEDIA_FILTER = (
    "Vídeo y audio (" + " ".join(f"*{e}" for e in sorted(MEDIA_EXTENSIONS)) + ");;"
    "Subtítulos (*.srt *.vtt);;Todos los archivos (*)"
)


def pick_media_files(parent) -> list[str]:
    files, _ = QFileDialog.getOpenFileNames(parent, "Elegir vídeos, audios o subtítulos", "", MEDIA_FILTER)
    return files


class NewJobDialog(QDialog):
    def __init__(self, settings: Settings, sources: list[str] | None = None, parent=None,
                 edit_job=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.edit_job = edit_job
        self.setWindowTitle("Nuevo trabajo" if edit_job is None else "Opciones del trabajo")
        self.setMinimumWidth(720)
        self.result_sources: list[tuple[SourceKind, str]] = []
        self.result_options: JobOptions | None = None

        root = QVBoxLayout(self)
        root.setSpacing(12)

        # --- Fuentes ---------------------------------------------------------
        src_box = QGroupBox("Qué quieres procesar")
        sl = QVBoxLayout(src_box)
        url_row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("Pega un enlace de YouTube o X y pulsa Intro")
        self.url_edit.returnPressed.connect(self._add_url)
        add_url = QPushButton("Añadir enlace")
        add_url.clicked.connect(self._add_url)
        add_files = QPushButton("Elegir archivos…")
        add_files.clicked.connect(self._add_files)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(add_url)
        url_row.addWidget(add_files)
        sl.addLayout(url_row)
        self.sources = QListWidget()
        self.sources.setMaximumHeight(110)
        self.sources.setAlternatingRowColors(True)
        sl.addWidget(self.sources)
        rm_row = QHBoxLayout()
        self.src_hint = QLabel()
        self.src_hint.setObjectName("Muted")
        self.src_hint.setWordWrap(True)
        rm = QPushButton("Quitar seleccionado")
        rm.setProperty("kind", "flat")
        rm.clicked.connect(self._remove_selected)
        rm_row.addWidget(self.src_hint, 1)
        rm_row.addWidget(rm)
        sl.addLayout(rm_row)

        sub_row = QHBoxLayout()
        self.use_subs = QCheckBox("Usar subtítulos existentes (VTT/SRT) en lugar de transcribir")
        self.subs_path = QLineEdit()
        self.subs_path.setPlaceholderText("Archivo VTT o SRT")
        self.subs_path.setEnabled(False)
        self.subs_btn = QPushButton("Elegir…")
        self.subs_btn.setEnabled(False)
        self.subs_btn.clicked.connect(self._pick_subs)
        self.use_subs.toggled.connect(self.subs_path.setEnabled)
        self.use_subs.toggled.connect(self.subs_btn.setEnabled)
        sub_row.addWidget(self.use_subs)
        sub_row.addWidget(self.subs_path, 1)
        sub_row.addWidget(self.subs_btn)
        sl.addLayout(sub_row)
        root.addWidget(src_box)

        # --- Transcripción y traducción -------------------------------------
        mid = QHBoxLayout()
        tr_box = QGroupBox("Transcripción")
        tf = QFormLayout(tr_box)
        self.lang = QComboBox()
        self.lang.addItem("Detectar automáticamente", None)
        for lang in languages.LANGUAGES:
            self.lang.addItem(lang.name, lang.code)
        lang_hint = QLabel("Indica el idioma si es catalán o castellano: la detección automática los confunde.")
        lang_hint.setObjectName("Muted")
        lang_hint.setWordWrap(True)
        self.model = QComboBox()
        for m in WHISPER_MODELS:
            self.model.addItem(f"{m} — {MODEL_HINTS.get(m, '')}", m)
        tf.addRow("Idioma del audio", self.lang)
        tf.addRow("", lang_hint)
        tf.addRow("Modelo Whisper", self.model)
        self.quality = QComboBox()
        for k, v in QUALITY_LABELS.items():
            self.quality.addItem(v, k)
        self.quality_label = QLabel("Calidad de descarga")
        tf.addRow(self.quality_label, self.quality)
        mid.addWidget(tr_box, 1)

        tl_box = QGroupBox("Traducir a")
        tg = QGridLayout(tl_box)
        self.target_checks: dict[str, QCheckBox] = {}
        for i, code in enumerate(TARGET_CHOICES):
            cb = QCheckBox(languages.name(code))
            cb.toggled.connect(self._refresh_burn_choices)
            self.target_checks[code] = cb
            tg.addWidget(cb, i // 2, i % 2)
        note = QLabel(f"Traducción local con {settings.ollama_model}. No sale nada del equipo.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        tg.addWidget(note, 4, 0, 1, 2)
        mid.addWidget(tl_box, 1)
        root.addLayout(mid)

        # --- Salidas -----------------------------------------------------------
        out_box = QGroupBox("Resultados")
        ol = QVBoxLayout(out_box)
        fmt_row = QHBoxLayout()
        fmt_row.addWidget(QLabel("Archivos:"))
        self.fmt_checks: dict[str, QCheckBox] = {}
        for k, label in (("txt", "TXT (texto limpio)"), ("srt", "SRT"), ("vtt", "VTT"), ("json", "JSON con tiempos")):
            cb = QCheckBox(label)
            self.fmt_checks[k] = cb
            fmt_row.addWidget(cb)
        fmt_row.addStretch(1)
        ol.addLayout(fmt_row)

        vid_row = QHBoxLayout()
        vid_row.addWidget(QLabel("Vídeo:"))
        self.video_group = QButtonGroup(self)
        self.video_radios: dict[str, QRadioButton] = {}
        for k, label in (("none", "No generar"), ("soft", "Pistas seleccionables"), ("burn", "Incrustados"), ("both", "Ambos")):
            rb = QRadioButton(label)
            self.video_group.addButton(rb)
            self.video_radios[k] = rb
            rb.toggled.connect(self._refresh_video_hint)
            vid_row.addWidget(rb)
        vid_row.addStretch(1)
        ol.addLayout(vid_row)

        opts_row = QHBoxLayout()
        self.burn_lang_label = QLabel("Idioma incrustado")
        self.burn_lang = QComboBox()
        self.container_label = QLabel("Contenedor")
        self.container = QComboBox()
        self.container.addItem("MP4 (compatible con todo)", "mp4")
        self.container.addItem("MKV (admite cualquier códec)", "mkv")
        opts_row.addWidget(self.burn_lang_label)
        opts_row.addWidget(self.burn_lang)
        opts_row.addSpacing(16)
        opts_row.addWidget(self.container_label)
        opts_row.addWidget(self.container)
        opts_row.addStretch(1)
        ol.addLayout(opts_row)
        self.video_hint = QLabel()
        self.video_hint.setObjectName("Muted")
        self.video_hint.setWordWrap(True)
        ol.addWidget(self.video_hint)
        root.addWidget(out_box)

        # --- Botones -----------------------------------------------------------
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        self.ok_btn = QPushButton("Añadir a la cola")
        self.ok_btn.setProperty("kind", "primary")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(self.ok_btn)
        root.addLayout(btns)

        if edit_job is not None:
            self._setup_edit(edit_job)
        else:
            self._apply_last(settings.last_options or {})
            for s in sources or []:
                self._add_source(s)
            self._refresh()

    def _setup_edit(self, job) -> None:
        """Modo edición: la fuente es fija; se cambian idiomas, modelo y salidas."""
        self.url_edit.setVisible(False)
        for w in self.findChildren(QPushButton):
            if w.text() in ("Añadir enlace", "Elegir archivos…", "Quitar seleccionado"):
                w.setVisible(False)
        item = QListWidgetItem(job.title)
        item.setToolTip(job.source)
        item.setData(Qt.ItemDataRole.UserRole, (job.source_kind, job.source))
        self.sources.addItem(item)
        self.sources.setMaximumHeight(44)
        self._apply_last(job.options.to_dict())
        if job.options.subtitle_path:
            self.use_subs.setChecked(True)
            self.subs_path.setText(job.options.subtitle_path)
        self._refresh()
        self.src_hint.setText("Al guardar se volverá a procesar: solo se repetirán las etapas afectadas por los cambios.")
        self.ok_btn.setText("Guardar y procesar")

    # ------------------------------------------------------------------
    def _apply_last(self, d: dict) -> None:
        opts = JobOptions.from_dict(d) if d else JobOptions(whisper_model=self.settings.whisper_model)
        idx = self.lang.findData(opts.source_language)
        self.lang.setCurrentIndex(max(0, idx))
        idx = self.model.findData(opts.whisper_model or self.settings.whisper_model)
        self.model.setCurrentIndex(max(0, idx))
        for code, cb in self.target_checks.items():
            cb.setChecked(code in opts.target_languages)
        for k, cb in self.fmt_checks.items():
            cb.setChecked(k in opts.formats)
        self.video_radios.get(opts.video_mode, self.video_radios["none"]).setChecked(True)
        self.container.setCurrentIndex(max(0, self.container.findData(opts.soft_container)))
        self.quality.setCurrentIndex(max(0, self.quality.findData(opts.download_quality or self.settings.download_quality)))
        self._refresh_burn_choices()
        if opts.burn_language:
            self.burn_lang.setCurrentIndex(max(0, self.burn_lang.findData(opts.burn_language)))

    def _add_source(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if text.lower().startswith(("http://", "https://")):
            try:
                url = validate_url(text)
            except DownloadError as exc:
                QMessageBox.warning(self, "Enlace no válido", f"{exc.message}\n{exc.hint}")
                return
            site = site_name(url)
            label = f"{site or 'Web'} · {url}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, (SourceKind.URL.value, url))
            if not site:
                item.setToolTip("Sitio no probado: yt-dlp lo intentará, pero la compatibilidad no está garantizada.")
        else:
            p = Path(text)
            kind = classify_path(p)
            if kind is None:
                QMessageBox.warning(self, "Formato no admitido", f"No se reconoce el tipo de archivo:\n{p.name}")
                return
            prefix = "Subtítulos" if kind == SourceKind.SUBTITLES else "Archivo"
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
        f, _ = QFileDialog.getOpenFileName(self, "Elegir subtítulos", "", "Subtítulos (*.srt *.vtt)")
        if f:
            self.subs_path.setText(f)

    def _items(self) -> list[tuple[str, str]]:
        return [self.sources.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.sources.count())]

    def _refresh(self) -> None:
        items = self._items()
        n = len(items)
        has_url = any(k == SourceKind.URL.value for k, _ in items)
        media = [i for i in items if i[0] != SourceKind.SUBTITLES.value]
        self.quality.setVisible(has_url)
        self.quality_label.setVisible(has_url)
        single_media = len(media) == 1 and n == 1
        self.use_subs.setEnabled(single_media)
        if not single_media:
            self.use_subs.setChecked(False)
        if n == 0:
            self.src_hint.setText("Añade al menos un enlace o archivo. También puedes arrastrarlos a la ventana principal.")
        elif n == 1:
            self.src_hint.setText("Se creará un trabajo.")
        else:
            self.src_hint.setText(f"Se crearán {n} trabajos con las mismas opciones; se procesarán uno detrás de otro.")
        self.ok_btn.setEnabled(n > 0)
        if self.edit_job is None:
            self.ok_btn.setText("Añadir a la cola" if n <= 1 else f"Añadir {n} trabajos a la cola")

    def _refresh_burn_choices(self) -> None:
        current = self.burn_lang.currentData()
        self.burn_lang.clear()
        self.burn_lang.addItem("Primer idioma traducido (o el original)", "")
        for code, cb in self.target_checks.items():
            if cb.isChecked():
                self.burn_lang.addItem(languages.name(code), code)
        self.burn_lang.addItem("Original", "original")
        idx = self.burn_lang.findData(current)
        self.burn_lang.setCurrentIndex(max(0, idx))

    def _video_mode(self) -> str:
        for k, rb in self.video_radios.items():
            if rb.isChecked():
                return k
        return "none"

    def _refresh_video_hint(self) -> None:
        mode = self._video_mode()
        burn = mode in ("burn", "both")
        soft = mode in ("soft", "both")
        self.burn_lang.setVisible(burn)
        self.burn_lang_label.setVisible(burn)
        self.container.setVisible(soft)
        self.container_label.setVisible(soft)
        texts = {
            "none": "Solo se generarán los archivos de subtítulos y texto.",
            "soft": "Pistas seleccionables: el vídeo se copia sin recodificar (sin pérdida y rápido); "
                    "cada idioma es una pista que se activa en el reproductor.",
            "burn": "Incrustados: el texto queda grabado en la imagen. Exige recodificar el vídeo, "
                    "lo que tarda y supone una pequeña pérdida de calidad.",
            "both": "Se generan los dos vídeos: uno con pistas seleccionables (sin recodificar) y otro con el texto incrustado.",
        }
        self.video_hint.setText(texts[mode])

    def _accept(self) -> None:
        items = self._items()
        if not items:
            return
        subs = ""
        if self.use_subs.isChecked():
            subs = self.subs_path.text().strip()
            if not subs or Path(subs).suffix.lower() not in SUBTITLE_EXTENSIONS or not Path(subs).is_file():
                QMessageBox.warning(self, "Subtítulos", "Elige un archivo VTT o SRT existente.")
                return
        formats = [k for k, cb in self.fmt_checks.items() if cb.isChecked()]
        if not formats and self._video_mode() == "none":
            QMessageBox.warning(self, "Resultados", "Elige al menos un formato de archivo o un tipo de vídeo.")
            return
        self.result_options = JobOptions(
            source_language=self.lang.currentData(),
            whisper_model=self.model.currentData(),
            target_languages=[k for k, cb in self.target_checks.items() if cb.isChecked()],
            formats=formats,
            video_mode=self._video_mode(),
            burn_language=self.burn_lang.currentData() or "",
            soft_container=self.container.currentData(),
            download_quality=self.quality.currentData(),
            subtitle_path=subs,
        )
        self.result_sources = [(SourceKind(k), v) for k, v in items]
        self.accept()
