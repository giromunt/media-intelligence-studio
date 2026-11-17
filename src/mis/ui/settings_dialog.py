"""Ajustes de la aplicación."""

from __future__ import annotations

import logging

import copy
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QThread, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from mis.core import languages
from mis.core.config import Settings
from mis.core.netpolicy import is_local_url
from mis.engines import tools
from mis.ui.layout import flow_row, cap_to_screen, fit_to_screen, scrollable
from mis.engines.downloader import QUALITY_LABELS
from mis.engines.transcriber import MODEL_HINTS, WHISPER_MODELS


class PathField(QWidget):
    def __init__(self, value: str, placeholder: str, mode: str = "file", file_filter: str = "") -> None:
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(value)
        self.edit.setPlaceholderText(placeholder)
        btn = QPushButton("Examinar…")
        btn.clicked.connect(self._browse)
        lay.addWidget(self.edit, 1)
        lay.addWidget(btn)
        self.mode = mode
        self.filter = file_filter

    def _browse(self) -> None:
        if self.mode == "dir":
            p = QFileDialog.getExistingDirectory(self, "Elegir carpeta", self.edit.text())
        else:
            p, _ = QFileDialog.getOpenFileName(self, "Elegir archivo", self.edit.text(), self.filter)
        if p:
            self.edit.setText(str(Path(p)))

    def text(self) -> str:
        return self.edit.text().strip()


class StylePreview(QWidget):
    """Fotograma de ejemplo con el subtítulo dibujado como quedará incrustado."""

    def __init__(self, style_provider) -> None:
        super().__init__()
        self.style_provider = style_provider
        self.setMinimumSize(240, 135)
        self.setMaximumHeight(190)

    def paintEvent(self, _e) -> None:
        from mis.ui.caption import paint_caption

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        fh = min(h, w * 9 / 16)
        fw = fh * 16 / 9
        frame = QRectF((w - fw) / 2, (h - fh) / 2, fw, fh)
        g = QLinearGradient(frame.topLeft(), frame.bottomRight())
        g.setColorAt(0, QColor("#6E8FA8"))
        g.setColorAt(0.55, QColor("#C9B79C"))
        g.setColorAt(1, QColor("#E7E2D8"))
        p.fillRect(frame, g)
        paint_caption(p, frame, "Así se verán los subtítulos\nincrustados en el vídeo", self.style_provider())
        p.end()


class ColorButton(QPushButton):
    changed = Signal()

    def __init__(self, color: str) -> None:
        super().__init__()
        self.color = color
        self.clicked.connect(self._pick)
        self._paint()

    def _paint(self) -> None:
        self.setMinimumWidth(96)
        self.setText(self.color.upper())
        fg = "#000" if QColor(self.color).lightness() > 128 else "#fff"
        self.setStyleSheet(f"background:{self.color}; color:{fg}; border:1px solid #99A; border-radius:6px; padding:5px 12px;")

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self, "Elegir color")
        if c.isValid():
            self.color = c.name()
            self._paint()
            self.changed.emit()


class _FwDownload(QThread):
    done = Signal(bool, str)

    def __init__(self, settings: Settings, model: str, parent=None) -> None:
        super().__init__(parent)
        from mis.core.cancel import CancelToken

        self.settings, self.model, self.token = settings, model, CancelToken()

    def run(self) -> None:
        from mis.core.errors import CancelledError, MISError
        from mis.engines import fastwhisper

        try:
            fastwhisper.download(self.settings, self.model, cancel=self.token)
            self.done.emit(True, "")
        except CancelledError:
            self.done.emit(False, "")
        except MISError as exc:
            logging.getLogger(__name__).warning("Descarga fallida: %s · %s", exc.message, getattr(exc, "detail", ""))
            self.done.emit(False, f"{exc.message}\n{exc.hint}")
        except Exception as exc:  # noqa: BLE001 - no mostrar trazas al usuario
            logging.getLogger(__name__).exception("Descarga fallida")
            self.done.emit(False, f"No se ha podido descargar el modelo ({type(exc).__name__}).")


class _Task(QThread):
    """Tarea en segundo plano cancelable (descargas pedidas por el usuario)."""

    done = Signal(bool, str)
    step = Signal(str)

    def __init__(self, fn, parent=None) -> None:
        super().__init__(parent)
        from mis.core.cancel import CancelToken

        self.fn, self.token = fn, CancelToken()

    def run(self) -> None:
        from mis.core.errors import CancelledError, MISError

        try:
            self.fn(self.token, lambda _f, text: self.step.emit(text))
            self.done.emit(True, "")
        except CancelledError:
            self.done.emit(False, "")
        except MISError as exc:
            logging.getLogger(__name__).warning("Descarga fallida: %s · %s", exc.message, getattr(exc, "detail", ""))
            self.done.emit(False, f"{exc.message}\n{exc.hint}")
        except Exception as exc:  # noqa: BLE001 - no mostrar trazas al usuario
            logging.getLogger(__name__).exception("Descarga fallida")
            self.done.emit(False, f"No se ha podido completar la descarga ({type(exc).__name__}).")


def _hint(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("Muted")
    lab.setWordWrap(True)
    return lab


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ajustes")
        self.setMinimumWidth(520)
        self.settings = copy.deepcopy(settings)
        s = self.settings
        exe = "Ejecutables (*.exe);;Todos los archivos (*)"

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        # General
        g = QWidget()
        gf = QFormLayout(g)
        self.workspace = PathField(s.workspace_dir, str(s.resolved_workspace()), "dir")
        gf.addRow("Carpeta de trabajo", self.workspace)
        gf.addRow("", _hint("Aquí se guardan los trabajos (descargas, transcripciones y resultados). "
                            "Los archivos originales que importas no se modifican."))
        self.copy_sources = QCheckBox("Copiar los archivos importados dentro del trabajo")
        self.copy_sources.setChecked(s.copy_local_sources)
        gf.addRow("", self.copy_sources)
        gf.addRow("", _hint("Desactivado: se usan en su ubicación original (ahorra espacio). "
                            "Actívalo si los originales están en un disco extraíble."))
        self.resume_queue = QCheckBox("Reanudar automáticamente la cola al abrir la aplicación")
        self.resume_queue.setChecked(s.resume_queue_on_start)
        gf.addRow("", self.resume_queue)
        from mis import __version__
        from mis.core import updates

        self.upd_status = QLabel(f"Versión instalada: {__version__}"
                                 + ("" if updates.can_self_update() else " (copia de código fuente: se actualiza con Actualizar.bat)"))
        self.upd_status.setWordWrap(True)
        self.upd_btn = QPushButton("Buscar actualizaciones")
        self.upd_btn.clicked.connect(self._check_updates)
        self._upd_task: _Task | None = None
        self._release = None
        ub = QWidget()
        ubl = QVBoxLayout(ub)
        ubl.setContentsMargins(0, 8, 0, 0)
        ubl.addWidget(self.upd_status)
        ubl.addWidget(self.upd_btn, 0, Qt.AlignmentFlag.AlignLeft)
        gf.addRow("Actualizaciones", ub)
        self.check_updates = QCheckBox("Comprobar si hay una versión nueva al abrir la aplicación")
        self.check_updates.setChecked(s.check_updates_on_start)
        gf.addRow("", self.check_updates)
        self.gh_token = QLineEdit()
        self.gh_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.gh_token.setPlaceholderText("Guardado en el Administrador de credenciales de Windows"
                                         if updates.get_token() else "Solo si el repositorio es privado")
        gf.addRow("Token de GitHub", self.gh_token)
        gf.addRow("", _hint("Solo se consulta github.com (la última versión publicada) cuando lo pides o si "
                            "activas la casilla. El token debe ser de solo lectura (Contents: Read)."))
        tabs.addTab(scrollable(g), "General")

        # Herramientas
        t = QWidget()
        tf = QFormLayout(t)
        self.ffmpeg = PathField(s.ffmpeg_path, str(tools.find_ffmpeg(s) or "Detección automática"), "file", exe)
        self.ffprobe = PathField(s.ffprobe_path, str(tools.find_ffprobe(s) or "Detección automática"), "file", exe)
        self.ytdlp = PathField(s.ytdlp_path, "yt-dlp incluido en la aplicación", "file", exe)
        self.search_root = PathField(s.tools_search_root, str(s.search_root()), "dir")
        tf.addRow("FFmpeg", self.ffmpeg)
        tf.addRow("ffprobe", self.ffprobe)
        tf.addRow("yt-dlp", self.ytdlp)
        tf.addRow("Buscar herramientas en", self.search_root)
        tf.addRow("", _hint("Si dejas un campo vacío se busca en el PATH y, después, dentro de esta carpeta "
                            "(solo lectura; nunca se modifica su contenido)."))
        self.ytdlp_btn = QPushButton("Actualizar yt-dlp")
        self.ytdlp_btn.setToolTip("Descarga la última versión oficial de yt-dlp desde github.com (verificada). "
                                  "Úsalo si YouTube o X dejan de descargar.")
        self.ytdlp_btn.clicked.connect(self._update_ytdlp)
        self.ytdlp_btn.setVisible(tools.is_frozen())
        self._ytdlp_task: _Task | None = None
        tf.addRow("", self.ytdlp_btn)
        tabs.addTab(scrollable(t), "Herramientas")

        # Whisper
        w = QWidget()
        wf = QFormLayout(w)
        self.fw_status = QLabel()
        self.fw_status.setWordWrap(True)
        self.fw_btn = QPushButton("Descargar modelo rápido")
        self.fw_btn.clicked.connect(self._download_fw)
        self._fw_thread: _FwDownload | None = None
        fw_box = QWidget()
        fwl = QVBoxLayout(fw_box)
        fwl.setContentsMargins(0, 0, 0, 8)
        fwl.addWidget(self.fw_status)
        fwl.addWidget(self.fw_btn, 0, Qt.AlignmentFlag.AlignLeft)
        wf.addRow("Transcripción rápida", fw_box)
        cands = tools.whisper_python_candidates(s)
        self.whisper_python = PathField(s.whisper_python, str(cands[0]) if cands else "python.exe con Whisper", "file", exe)
        wf.addRow("Python con Whisper", self.whisper_python)
        wf.addRow("", _hint("Por defecto se usa el entorno existente D:\\Whisper\\.venv si está presente."))
        self.backend = QComboBox()
        for k, v in (("auto", "Automático (rápido si el modelo está descargado)"), ("openai-whisper", "openai-whisper (D:\\Whisper)"), ("faster-whisper", "Solo faster-whisper")):
            self.backend.addItem(v, k)
        self.backend.setCurrentIndex(max(0, self.backend.findData(s.whisper_backend)))
        wf.addRow("Motor", self.backend)
        self.model = QComboBox()
        for m in WHISPER_MODELS:
            self.model.addItem(f"{m} — {MODEL_HINTS.get(m, '')}", m)
        self.model.setCurrentIndex(max(0, self.model.findData(s.whisper_model)))
        self.model.currentIndexChanged.connect(self._refresh_fw)
        wf.addRow("Modelo por defecto", self.model)
        self.model_dir = PathField(s.whisper_model_dir, str(tools.default_whisper_cache()), "dir")
        wf.addRow("Carpeta de modelos", self.model_dir)
        self.allow_dl = QCheckBox("Permitir descargar modelos que falten")
        self.allow_dl.setChecked(s.whisper_allow_download)
        wf.addRow("", self.allow_dl)
        wf.addRow("", _hint("La descarga de modelos es una conexión externa (servidores de OpenAI o Hugging Face) "
                            "y puede ocupar varios GB. Desactivada por defecto."))
        self.threads = QSpinBox()
        self.threads.setRange(0, 64)
        self.threads.setSpecialValueText("Automático")
        self.threads.setValue(s.whisper_threads)
        wf.addRow("Hilos de CPU", self.threads)
        tabs.addTab(scrollable(w), "Whisper")
        self._refresh_fw()

        # Traducción
        tr = QWidget()
        trf = QFormLayout(tr)
        from mis.engines import nmt

        trf.addRow("", _hint("Hay traductores especializados que funcionan en este equipo y son mucho más rápidos que "
                             "el modelo de Ollama: Aina (Projecte Aina) para el catalán y OPUS-MT (Universidad de "
                             "Helsinki) de inglés a castellano. Sirven para subtítulos y para libros. Con «Automático» "
                             "se usan en cuanto los descargas; para el resto de idiomas se usa el modelo de Ollama."))
        self._nmt_tasks: dict = {}
        self._nmt_rows: dict = {}
        self.engine_combos: dict[str, QComboBox] = {}
        for tgt_l in ("ca", "es"):
            lang_name = languages.name(tgt_l).lower()
            combo = QComboBox()
            combo.addItem("Automático (el especializado si está descargado)", "auto")
            combo.addItem("Siempre el traductor especializado", "nmt")
            combo.addItem("Siempre el modelo de Ollama", "ollama")
            combo.setCurrentIndex(max(0, combo.findData((s.translation_engines or {}).get(tgt_l, "auto"))))
            self.engine_combos[tgt_l] = combo
            trf.addRow(f"Traducir al {lang_name} con", combo)
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 6)
            bl.setSpacing(4)
            for (_src_l, t), m in nmt.CATALOG.items():
                if t != tgt_l:
                    continue
                lab = QLabel()
                lab.setWordWrap(True)
                btn = QPushButton()
                btn.setProperty("kind", "flat")
                btn.clicked.connect(lambda _c=False, m=m: self._download_nmt(m))
                self._nmt_rows[m.pair] = (m, lab, btn)
                bl.addWidget(flow_row(lab, btn, hspacing=8))
            trf.addRow(f"Traductores al {lang_name}", box)
        self.ca_engine = self.engine_combos["ca"]
        self._refresh_nmt()
        self.ollama_url = QLineEdit(s.ollama_url)
        trf.addRow("Dirección de Ollama", self.ollama_url)
        self.ollama_model = QLineEdit(s.ollama_model)
        trf.addRow("Modelo", self.ollama_model)
        self.batch = QSpinBox()
        self.batch.setRange(1, 40)
        self.batch.setValue(s.translation_batch_size)
        trf.addRow("Segmentos por petición", self.batch)
        self.context = QSpinBox()
        self.context.setRange(0, 10)
        self.context.setValue(s.translation_context_lines)
        trf.addRow("Líneas de contexto", self.context)
        self.temp = QDoubleSpinBox()
        self.temp.setRange(0, 1.5)
        self.temp.setSingleStep(0.1)
        self.temp.setValue(s.translation_temperature)
        trf.addRow("Temperatura", self.temp)
        self.glossary = QPlainTextEdit(s.glossary)
        self.glossary.setPlaceholderText("Una entrada por línea, p. ej.:\nauditoría = audit\nBDO = BDO")
        self.glossary.setMaximumHeight(110)
        trf.addRow("Glosario", self.glossary)
        self.spellcheck = QCheckBox("Revisar la ortografía de las traducciones y corregir palabras inexistentes")
        self.spellcheck.setChecked(s.spellcheck_translations)
        trf.addRow("", self.spellcheck)
        trf.addRow("", _hint("Usa diccionarios de LibreOffice instalados en este equipo. Si el modelo inventa una palabra, "
                             "se le pide que la corrija y, si no lo logra, el segmento se marca con una sugerencia."))
        trf.addRow("", _hint("Solo se admiten direcciones de este equipo (localhost). "
                             "La transcripción nunca se envía a servicios externos."))
        tabs.addTab(scrollable(tr), "Traducción")

        # Subtítulos
        st = QWidget()
        sf = QFormLayout(st)
        self.max_chars = QSpinBox()
        self.max_chars.setRange(20, 80)
        self.max_chars.setValue(s.max_line_chars)
        sf.addRow("Caracteres por línea", self.max_chars)
        self.max_lines = QSpinBox()
        self.max_lines.setRange(1, 3)
        self.max_lines.setValue(s.max_lines)
        sf.addRow("Líneas por subtítulo", self.max_lines)
        self.split = QCheckBox("Dividir subtítulos demasiado largos")
        self.split.setChecked(s.split_long_segments)
        sf.addRow("", self.split)
        self.max_secs = QDoubleSpinBox()
        self.max_secs.setRange(2, 20)
        self.max_secs.setValue(s.max_segment_seconds)
        self.max_secs.setSuffix(" s")
        sf.addRow("Duración máxima", self.max_secs)
        sf.addRow(QLabel(" "))
        self.font = QLineEdit(s.burn_font)
        sf.addRow("Fuente (incrustados)", self.font)
        self.font_size = QSpinBox()
        self.font_size.setRange(10, 72)
        self.font_size.setValue(s.burn_font_size)
        sf.addRow("Tamaño", self.font_size)
        colors = QHBoxLayout()
        colors.setSpacing(6)
        self.color_text = ColorButton(s.burn_primary_color)
        self.color_outline = ColorButton(s.burn_outline_color)
        colors.addWidget(QLabel("Texto"))
        colors.addWidget(self.color_text)
        colors.addSpacing(12)
        colors.addWidget(QLabel("Contorno"))
        colors.addWidget(self.color_outline)
        colors.addStretch(1)
        sf.addRow("Colores", colors)
        self.outline = QSpinBox()
        self.outline.setRange(0, 6)
        self.outline.setValue(s.burn_outline)
        sf.addRow("Grosor del contorno", self.outline)
        self.box = QCheckBox("Caja de fondo en lugar de contorno")
        self.box.setChecked(s.burn_box_background)
        sf.addRow("", self.box)
        self.margin = QSpinBox()
        self.margin.setRange(0, 200)
        self.margin.setValue(s.burn_margin_v)
        self.position = QComboBox()
        self.position.addItem("Abajo", "bottom")
        self.position.addItem("Arriba", "top")
        self.position.setCurrentIndex(max(0, self.position.findData(s.burn_position)))
        sf.addRow("Posición", self.position)
        sf.addRow("Margen vertical", self.margin)
        self.crf = QSpinBox()
        self.crf.setRange(14, 30)
        self.crf.setValue(s.burn_crf)
        sf.addRow("Calidad (CRF)", self.crf)
        sf.addRow("", _hint("CRF más bajo = más calidad y archivos más grandes. 18–22 es un buen equilibrio."))
        st_wrap = QWidget()
        sw = QVBoxLayout(st_wrap)
        sw.setContentsMargins(0, 8, 0, 0)
        prev_row = QHBoxLayout()
        self.preview = StylePreview(self._style_settings)

        prev_row.addWidget(self.preview, 3)
        prev_txt = QVBoxLayout()
        prev_txt.addWidget(QLabel("Vista previa"))
        prev_txt.addWidget(_hint("Así quedarán los subtítulos incrustados en un vídeo 16:9. "
                                 "El reproductor del editor usa el mismo estilo."))
        prev_txt.addStretch(1)
        prev_row.addLayout(prev_txt, 2)
        sw.addLayout(prev_row)
        sw.addWidget(scrollable(st), 1)
        for w in (self.font_size, self.outline, self.margin, self.max_chars):
            w.valueChanged.connect(self.preview.update)
        self.font.textChanged.connect(self.preview.update)
        self.box.toggled.connect(self.preview.update)
        self.position.currentIndexChanged.connect(self.preview.update)
        self.color_text.changed.connect(self.preview.update)
        self.color_outline.changed.connect(self.preview.update)
        tabs.addTab(st_wrap, "Subtítulos")

        # Análisis (resúmenes, informes y capturas)
        an = QWidget()
        anf = QFormLayout(an)
        anf.addRow("", _hint("Resúmenes, informes y descripción de capturas se generan con Ollama en este equipo. "
                             "Vacío = el mismo modelo que la traducción."))
        self.analysis_model = QLineEdit(s.analysis_model)
        self.analysis_model.setPlaceholderText(s.ollama_model)
        anf.addRow("Modelo para resúmenes", self.analysis_model)
        self.vision_model = QLineEdit(s.vision_model)
        self.vision_model.setPlaceholderText(s.ollama_model)
        anf.addRow("Modelo con visión", self.vision_model)
        anf.addRow("", _hint("Debe admitir imágenes (gemma3:4b sí; gemma3:1b no). Con 16 GB de RAM, "
                             "evita modelos de más de 12B."))
        self.analysis_timeout = QSpinBox()
        self.analysis_timeout.setRange(60, 7200)
        self.analysis_timeout.setSuffix(" s")
        self.analysis_timeout.setValue(s.analysis_timeout_s)
        anf.addRow("Tiempo máximo por petición", self.analysis_timeout)
        self.cap_sens = QSpinBox()
        self.cap_sens.setRange(0, 100)
        self.cap_sens.setSuffix(" %")
        self.cap_sens.setValue(int(round(s.capture_sensitivity * 100)))
        anf.addRow("Sensibilidad de capturas", self.cap_sens)
        anf.addRow("", _hint("Más alta = detecta cambios pequeños (una línea nueva en una diapositiva); "
                             "más baja = solo cambios de diapositiva o de pantalla."))
        self.cap_interval = QDoubleSpinBox()
        self.cap_interval.setRange(0.25, 10)
        self.cap_interval.setSingleStep(0.25)
        self.cap_interval.setSuffix(" s")
        self.cap_interval.setValue(s.capture_interval)
        anf.addRow("Revisar la imagen cada", self.cap_interval)
        self.max_caps = QSpinBox()
        self.max_caps.setRange(1, 500)
        self.max_caps.setValue(s.max_captures)
        anf.addRow("Máximo de capturas", self.max_caps)
        tabs.addTab(scrollable(an), "Análisis")

        # Hablantes
        sp = QWidget()
        spf = QFormLayout(sp)
        spf.addRow("", _hint("Para saber quién habla en cada frase. Se hace en este equipo con dos modelos pequeños; "
                             "el audio no sale del ordenador."))
        self.spk_status = QLabel()
        self.spk_status.setWordWrap(True)
        self.spk_btn = QPushButton()
        self.spk_btn.clicked.connect(self._download_speakers)
        self._spk_task: _Task | None = None
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 8)
        bl.addWidget(self.spk_status)
        bl.addWidget(self.spk_btn, 0, Qt.AlignmentFlag.AlignLeft)
        spf.addRow("Modelos", box)
        self.spk_threshold = QSpinBox()
        self.spk_threshold.setRange(10, 90)
        self.spk_threshold.setSuffix(" %")
        self.spk_threshold.setValue(int(round(s.speaker_threshold * 100)))
        spf.addRow("Umbral de agrupación", self.spk_threshold)
        spf.addRow("", _hint("Solo se usa con «número automático» de personas. Más bajo = separa más voces; "
                             "si junta dos personas en una, bájalo; si parte a una persona en dos, súbelo. "
                             "Lo más fiable es indicar el número de personas al crear el trabajo."))
        tabs.addTab(scrollable(sp), "Hablantes")
        self._refresh_speakers()

        # Descargas
        d = QWidget()
        df = QFormLayout(d)
        self.quality = QComboBox()
        for k, v in QUALITY_LABELS.items():
            self.quality.addItem(v, k)
        self.quality.setCurrentIndex(max(0, self.quality.findData(s.download_quality)))
        df.addRow("Calidad por defecto", self.quality)
        self.cookies = QComboBox()
        for k, v in (("", "No usar"), ("chrome", "Chrome"), ("edge", "Edge"), ("firefox", "Firefox"), ("brave", "Brave")):
            self.cookies.addItem(v, k)
        self.cookies.setCurrentIndex(max(0, self.cookies.findData(s.cookies_from_browser)))
        df.addRow("Sesión del navegador", self.cookies)
        df.addRow("", _hint("Solo para contenido al que ya tienes acceso legítimo con tu cuenta (p. ej. publicaciones de X "
                            "que exigen iniciar sesión). yt-dlp leerá las cookies de ese navegador en este equipo; "
                            "no se guardan en la aplicación."))
        tabs.addTab(scrollable(d), "Descargas")

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("Guardar")
        ok.setProperty("kind", "primary")
        ok.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        root.addLayout(btns)
        self._finish_layout()

    # --- traductores especializados -------------------------------------------
    def _refresh_nmt(self) -> None:
        from mis.engines import nmt

        for pair, (m, lab, btn) in self._nmt_rows.items():
            if pair in self._nmt_tasks:
                continue
            ready = nmt.model_ready(m)
            src = languages.name(m.src)
            size = f"{m.approx_mb / 1000:.1f} GB".replace(".", ",") if m.approx_mb >= 1000 else f"{m.approx_mb} MB"
            lab.setText(f"{'✓ ' if ready else ''}{m.family}: {src} → {languages.name(m.tgt).lower()}"
                        + ("" if ready else f" · unos {size}"))
            btn.setText("Descargar")
            btn.setVisible(not ready)

    def _download_nmt(self, m) -> None:
        from mis.engines import nmt

        task = self._nmt_tasks.get(m.pair)
        if task is not None:
            task.token.cancel()
            return
        size = f"{m.approx_mb / 1000:.1f} GB".replace(".", ",") if m.approx_mb >= 1000 else f"{m.approx_mb} MB"
        extra = (" Después se prepara en este equipo (alrededor de un minuto y unos 2 GB de memoria) y ocupa unos 250 MB."
                 if m.kind == "opus-zip" else "")
        if QMessageBox.question(
            self, "Descargar traductor",
            f"Se descargará el traductor {m.label} (unos {size}) desde {m.host}. Licencia {m.license}.{extra}\n\n"
            "Solo se descarga el modelo: tus textos se traducen en este equipo y no salen de él.\n\n¿Descargar ahora?",
        ) != QMessageBox.StandardButton.Yes:
            return
        _m, lab, btn = self._nmt_rows[m.pair]
        task = _Task(lambda tok, prog: nmt.download_model(m, tok, prog), self)
        task.step.connect(lab.setText)

        def done(ok, msg, pair=m.pair):
            self._nmt_tasks.pop(pair, None)
            self._refresh_nmt()
            if not ok and msg:
                QMessageBox.warning(self, "Traductor", msg)

        task.done.connect(done)
        self._nmt_tasks[m.pair] = task
        btn.setText("Cancelar")
        task.start()

    # --- actualizaciones ------------------------------------------------------
    def _token(self):
        from mis.core import updates

        return self.gh_token.text().strip() or updates.get_token()

    def _check_updates(self) -> None:
        from mis.core import updates

        if self._upd_task is not None:
            self._upd_task.token.cancel()
            return
        if self._release is not None and self._release.newer and updates.can_self_update():
            return self._install_update()
        result = {}
        token = self._token()

        def work(tok, prog):
            result["rel"] = updates.check(token)

        def done(ok, msg):
            self._upd_task = None
            self.upd_btn.setText("Buscar actualizaciones")
            if not ok:
                self.upd_status.setText(msg.replace("\n", " ") or "Consulta cancelada.")
                return
            rel = result.get("rel")
            self._release = rel
            if rel is None or not rel.newer:
                from mis import __version__

                self.upd_status.setText(f"Tienes la última versión ({__version__}).")
            elif updates.can_self_update():
                self.upd_status.setText(f"Hay una versión nueva: {rel.version}.\n{rel.notes[:400]}")
                self.upd_btn.setText(f"Descargar e instalar la {rel.version}")
            else:
                self.upd_status.setText(f"Hay una versión nueva: {rel.version}. En esta copia de código fuente, "
                                        "actualiza con Actualizar.bat o usa el instalador.")

        self.upd_status.setText("Consultando github.com…")
        self._upd_task = _Task(work, self)
        self._upd_task.done.connect(done)
        self.upd_btn.setText("Cancelar")
        self._upd_task.start()

    def _install_update(self) -> None:
        from mis.core import updates

        rel = self._release
        mb = rel.size / 1e6 if rel.size else 0
        if QMessageBox.question(
            self, "Instalar actualización",
            f"Se descargará la versión {rel.version} (unos {mb:.0f} MB) desde github.com y se instalará. "
            "La aplicación se cerrará y volverá a abrirse sola. Los trabajos y ajustes se conservan.\n\n"
            "Si hay un trabajo en curso, se reanudará al volver a abrir.\n\n¿Continuar?",
        ) != QMessageBox.StandardButton.Yes:
            return
        result = {}
        token = self._token()

        def work(tok, prog):
            result["path"] = updates.download_installer(rel, token, tok, prog)

        def done(ok, msg):
            self._upd_task = None
            if not ok:
                self.upd_btn.setText(f"Descargar e instalar la {rel.version}")
                if msg:
                    QMessageBox.warning(self, "Actualización", msg)
                return
            try:
                updates.launch_installer(result["path"])
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Actualización", str(getattr(exc, "message", exc)))
                return
            from PySide6.QtWidgets import QApplication

            QApplication.instance().quit()

        self._upd_task = _Task(work, self)
        self._upd_task.step.connect(self.upd_status.setText)
        self._upd_task.done.connect(done)
        self.upd_btn.setText("Cancelar descarga")
        self._upd_task.start()

    def _update_ytdlp(self) -> None:
        from mis.core import updates

        if self._ytdlp_task is not None:
            self._ytdlp_task.token.cancel()
            return
        if QMessageBox.question(self, "Actualizar yt-dlp",
                                "Se descargará la última versión oficial de yt-dlp (unos 18 MB) desde github.com "
                                "y se comprobará su suma SHA-256.\n\n¿Continuar?") != QMessageBox.StandardButton.Yes:
            return

        def done(ok, msg):
            self._ytdlp_task = None
            self.ytdlp_btn.setText("Actualizar yt-dlp")
            if ok:
                QMessageBox.information(self, "yt-dlp", "yt-dlp actualizado. Las próximas descargas usarán esta versión.")
            elif msg:
                QMessageBox.warning(self, "yt-dlp", msg)

        self._ytdlp_task = _Task(lambda tok, prog: updates.update_ytdlp(tok, prog), self)
        self._ytdlp_task.step.connect(lambda t: self.ytdlp_btn.setText(t[:40]))
        self._ytdlp_task.done.connect(done)
        self._ytdlp_task.start()

    # --- hablantes ----------------------------------------------------------
    def _refresh_speakers(self) -> None:
        from mis.engines import speakers

        if self._spk_task is not None:
            return
        if speakers.models_ready():
            self.spk_status.setText("✓ Modelos descargados.")
            self.spk_btn.setVisible(False)
        else:
            self.spk_status.setText(f"Necesita descargar una vez dos modelos (unos {speakers.DOWNLOAD_MB} MB) "
                                    f"desde {speakers.SOURCE_HOST}.")
            self.spk_btn.setText("Descargar modelos de hablantes")
            self.spk_btn.setVisible(True)

    def _download_speakers(self) -> None:
        from mis.engines import speakers

        if self._spk_task is not None:
            self._spk_task.token.cancel()
            return
        if QMessageBox.question(
            self, "Descargar modelos",
            f"Se descargarán dos modelos (unos {speakers.DOWNLOAD_MB} MB) desde {speakers.SOURCE_HOST}: "
            "segmentación pyannote 3.0 (licencia MIT) y reconocimiento de voz WeSpeaker (Apache 2.0).\n\n"
            "Solo se descargan los modelos: tus audios no salen del equipo.\n\n¿Descargar ahora?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self._spk_task = _Task(lambda tok, prog: speakers.download_models(tok, prog), self)
        self._spk_task.step.connect(self.spk_status.setText)
        self._spk_task.done.connect(self._speakers_done)
        self.spk_btn.setText("Cancelar descarga")
        self._spk_task.start()

    def _speakers_done(self, ok: bool, message: str) -> None:
        self._spk_task = None
        self._refresh_speakers()
        if not ok and message:
            QMessageBox.warning(self, "Modelos de hablantes", message)

    # --- faster-whisper ---------------------------------------------------
    def _refresh_fw(self) -> None:
        from mis.engines import fastwhisper

        model = self.model.currentData() or "medium"
        if self._fw_thread is not None:
            return
        if not fastwhisper.package_available():
            self.fw_status.setText("faster-whisper no está instalado. " + tools.repair_hint())
            self.fw_btn.setVisible(False)
        elif fastwhisper.model_ready(self.settings, model):
            self.fw_status.setText(f"✓ Modelo rápido «{model}» descargado. Con el motor «Automático» se usa siempre.")
            self.fw_btn.setVisible(False)
        else:
            mb = fastwhisper.DOWNLOAD_MB.get(model, 0)
            self.fw_status.setText(f"Transcribe unas 3–4 veces más rápido en CPU con la misma calidad. "
                                   f"Necesita descargar una vez el modelo «{model}» (unos {mb:,} MB).".replace(",", "."))
            self.fw_btn.setVisible(True)
            self.fw_btn.setText(f"Descargar modelo rápido «{model}»")

    def _download_fw(self) -> None:
        from mis.engines import fastwhisper

        if self._fw_thread is not None:
            self._fw_thread.token.cancel()
            return
        model = self.model.currentData() or "medium"
        mb = fastwhisper.DOWNLOAD_MB.get(model, 0)
        answer = QMessageBox.question(
            self, "Descargar modelo",
            f"Se descargará el modelo «{model}» de faster-whisper desde {fastwhisper.SOURCE_HOST} "
            f"(unos {mb:,} MB).\n\nSolo se descarga el modelo: tus vídeos, audios y textos no salen del equipo."
            "\n\n¿Descargar ahora?".replace(",", "."),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._fw_thread = _FwDownload(self.settings, model, self)
        self._fw_thread.done.connect(self._fw_done)
        self.fw_status.setText(f"Descargando «{model}»… puedes seguir usando la aplicación cuando termine.")
        self.fw_btn.setText("Cancelar descarga")
        self._fw_thread.start()

    def _fw_done(self, ok: bool, message: str) -> None:
        self._fw_thread = None
        self._refresh_fw()
        if not ok and message:
            QMessageBox.warning(self, "Descarga del modelo", message)

    def reject(self) -> None:
        for t in (self._fw_thread, self._spk_task, self._upd_task, self._ytdlp_task, *self._nmt_tasks.values()):
            if t is not None:
                t.token.cancel()
                t.wait(10000)
        super().reject()

    def _finish_layout(self) -> None:
        for form in self.findChildren(QFormLayout):
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        cap_to_screen(self)
        fit_to_screen(self, 880, 660)

    def _style_settings(self) -> Settings:
        s = copy.copy(self.settings)
        s.burn_font = self.font.text().strip() or "Arial"
        s.burn_font_size = self.font_size.value()
        s.burn_primary_color = self.color_text.color
        s.burn_outline_color = self.color_outline.color
        s.burn_outline = self.outline.value()
        s.burn_box_background = self.box.isChecked()
        s.burn_margin_v = self.margin.value()
        s.burn_position = self.position.currentData()
        return s

    def _save(self) -> None:
        if not is_local_url(self.ollama_url.text().strip()):
            QMessageBox.warning(
                self, "Dirección no permitida",
                "La dirección de Ollama debe ser de este equipo (p. ej. http://127.0.0.1:11434).\n"
                "El envío de datos a servicios externos está desactivado en esta versión.",
            )
            return
        s = self.settings
        s.workspace_dir = self.workspace.text()
        s.copy_local_sources = self.copy_sources.isChecked()
        s.resume_queue_on_start = self.resume_queue.isChecked()
        s.check_updates_on_start = self.check_updates.isChecked()
        if self.gh_token.text().strip():
            from mis.core import updates

            if not updates.set_token(self.gh_token.text().strip()):
                QMessageBox.warning(self, "Token de GitHub",
                                    "No se ha podido guardar el token en el almacén de credenciales.")
        s.spellcheck_translations = self.spellcheck.isChecked()
        s.ffmpeg_path = self.ffmpeg.text()
        s.ffprobe_path = self.ffprobe.text()
        s.ytdlp_path = self.ytdlp.text()
        s.tools_search_root = self.search_root.text()
        s.whisper_python = self.whisper_python.text()
        s.whisper_backend = self.backend.currentData()
        s.whisper_model = self.model.currentData()
        s.whisper_model_dir = self.model_dir.text()
        s.whisper_allow_download = self.allow_dl.isChecked()
        s.whisper_threads = self.threads.value()
        s.ollama_url = self.ollama_url.text().strip()
        s.ollama_model = self.ollama_model.text().strip() or "gemma3:4b"
        s.translation_batch_size = self.batch.value()
        s.translation_context_lines = self.context.value()
        s.translation_temperature = self.temp.value()
        s.translation_engines = {**(s.translation_engines or {}),
                                 **{k: c.currentData() for k, c in self.engine_combos.items()}}
        s.glossary = self.glossary.toPlainText()
        s.max_line_chars = self.max_chars.value()
        s.max_lines = self.max_lines.value()
        s.split_long_segments = self.split.isChecked()
        s.max_segment_seconds = self.max_secs.value()
        s.burn_font = self.font.text().strip() or "Arial"
        s.burn_font_size = self.font_size.value()
        s.burn_primary_color = self.color_text.color
        s.burn_outline_color = self.color_outline.color
        s.burn_outline = self.outline.value()
        s.burn_box_background = self.box.isChecked()
        s.burn_margin_v = self.margin.value()
        s.burn_position = self.position.currentData()
        s.burn_crf = self.crf.value()
        s.analysis_model = self.analysis_model.text().strip()
        s.vision_model = self.vision_model.text().strip()
        s.analysis_timeout_s = self.analysis_timeout.value()
        s.capture_sensitivity = self.cap_sens.value() / 100.0
        s.capture_interval = self.cap_interval.value()
        s.max_captures = self.max_caps.value()
        s.speaker_threshold = self.spk_threshold.value() / 100.0
        s.download_quality = self.quality.currentData()
        s.cookies_from_browser = self.cookies.currentData()
        for path in (s.ffmpeg_path, s.ffprobe_path, s.ytdlp_path, s.whisper_python):
            if path and not Path(path).is_file():
                QMessageBox.warning(self, "Ruta no encontrada", f"No existe el archivo:\n{path}")
                return
        self.accept()
