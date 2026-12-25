"""Preferencias persistentes de la aplicación (JSON en ``data/settings.json``)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from mis.core import paths

log = logging.getLogger(__name__)

SETTINGS_FILE = "settings.json"


@dataclass
class Settings:
    # --- General ---
    workspace_dir: str = ""  # vacío = <app>/workspace
    copy_local_sources: bool = False  # copiar los archivos importados al trabajo

    # --- Herramientas (vacío = detección automática) ---
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    ytdlp_path: str = ""  # vacío = módulo yt_dlp del entorno de la app
    tools_search_root: str = ""  # vacío = carpeta padre de la app (p. ej. D:\Whisper)

    # --- Whisper ---
    whisper_python: str = ""  # vacío = autodetección (<padre>\.venv, entorno de la app)
    whisper_backend: str = "auto"  # auto (faster-whisper si hay modelo) | openai-whisper | faster-whisper
    fw_model_dir: str = ""  # vacío = data/models/faster-whisper
    whisper_model: str = "medium"
    whisper_model_dir: str = ""  # vacío = caché por defecto del motor
    whisper_allow_download: bool = False  # descargar el modelo si falta (operación externa)
    whisper_threads: int = 0  # 0 = automático
    faster_whisper_compute_type: str = "int8"

    # --- Podcasts (v0.9) ---
    podcast_model: str = "small"  # modelo de Whisper para indexar (rápido en CPU)
    podcast_keep_audio: bool = False  # conservar el mp3 tras indexar (si no, se escucha en línea)
    podcast_summaries: bool = True  # resumen con Ollama al terminar cada episodio (v0.10)
    podcast_laughs: bool = True  # detectar risas con YAMNet antes de borrar el audio (v0.10)
    podcast_check_on_start: bool = True  # al abrir, buscar episodios nuevos y actualizar escuchas (v0.11)
    podcast_auto_index_new: bool = False  # poner en cola los episodios nuevos que encuentre (v0.11)
    podcast_export_dir: str = ""  # vacío = Documentos\Media Intelligence Studio\Podcasts
    podcast_audio_dir: str = ""  # mp3 descargados; vacío = «Audio» junto a las transcripciones (v0.12)

    # --- Traducción (Ollama local) ---
    translation_engine: str = "ollama"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "gemma3:4b"
    translation_batch_size: int = 10
    translation_context_lines: int = 3
    translation_temperature: float = 0.1
    spellcheck_translations: bool = True
    translation_timeout_s: int = 300
    glossary: str = ""  # una entrada por línea: término = traducción
    translation_engines: dict = field(default_factory=dict)  # idioma -> auto | nmt | ollama | translategemma | salamandrata
    translategemma_model: str = "translategemma:4b"  # translategemma:12b solo con más de 16 GB de RAM (v0.13)

    # --- Análisis (resúmenes, informes, capturas) ---
    analysis_model: str = ""  # vacío = el modelo de traducción
    vision_model: str = ""  # vacío = el modelo de traducción (gemma3:4b admite imágenes)
    analysis_timeout_s: int = 900
    capture_sensitivity: float = 0.5  # 0 = solo cambios grandes, 1 = cualquier cambio
    capture_interval: float = 1.0  # segundos entre muestras
    max_captures: int = 60

    # --- Hablantes ---
    speaker_threshold: float = 0.3  # más bajo = separa más voces (solo con número automático)

    # --- Subtítulos ---
    max_line_chars: int = 42
    max_lines: int = 2
    split_long_segments: bool = True
    max_segment_seconds: float = 7.0

    # --- Estilo de incrustación (burn-in) ---
    burn_font: str = "Arial"
    burn_font_size: int = 22
    burn_primary_color: str = "#FFFFFF"
    burn_outline_color: str = "#000000"
    burn_outline: int = 2
    burn_box_background: bool = False
    burn_margin_v: int = 28
    burn_position: str = "bottom"  # bottom | top
    burn_crf: int = 20
    burn_preset: str = "medium"

    # --- Descargas ---
    download_quality: str = "1080"  # best | 1080 | 720 | 480 | audio
    cookies_from_browser: str = ""  # vacío = no usar cookies del navegador

    # --- Cola ---
    resume_queue_on_start: bool = True
    ui_language: str = "es"  # idioma de la interfaz: es | ca | en (se aplica al reiniciar)
    check_updates_on_start: bool = False  # consulta github.com al abrir (solo la versión instalada)

    # --- Interfaz / último trabajo ---
    last_options: dict = field(default_factory=dict)
    window_geometry: str = ""
    last_import_dir: str = ""  # carpeta del último «Importar archivos…»
    settings_version: int = 2

    # ------------------------------------------------------------------
    def resolved_workspace(self) -> Path:
        p = Path(self.workspace_dir) if self.workspace_dir else paths.default_workspace()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def resolved_analysis_model(self) -> str:
        return self.analysis_model.strip() or self.ollama_model

    def resolved_vision_model(self) -> str:
        return self.vision_model.strip() or self.ollama_model

    def search_root(self) -> Path:
        if self.tools_search_root:
            return Path(self.tools_search_root)
        if paths.is_installed():
            return guess_tools_root() or paths.app_root().parent
        return paths.app_root().parent

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        known = {f.name for f in fields(cls)}
        clean = {k: v for k, v in data.items() if k in known}
        version = int(data.get("settings_version", 1))
        s = cls(**clean)
        if version < 2:
            # v0.2: temperatura más baja (menos palabras inventadas por el modelo).
            if s.translation_temperature == 0.2:
                s.translation_temperature = 0.1
            s.settings_version = 2
        return s


def guess_tools_root() -> Path | None:
    """Versión instalada: carpeta con las herramientas existentes (p. ej. ``D:\\Whisper``).

    Busca una carpeta «Whisper» en la raíz de cada unidad que contenga un entorno
    Python o FFmpeg. Solo comprueba existencia de rutas; no lee ni modifica nada.
    """
    import string

    letters = string.ascii_uppercase[2:] if os.name == "nt" else ""
    roots = [Path(f"{d}:\\") for d in letters] if letters else [Path.home()]
    for root in roots:
        try:
            if not root.exists():
                continue
            for name in ("Whisper", "whisper"):
                cand = root / name
                if (cand / ".venv").is_dir() or any(cand.glob("ffmpeg*")):
                    return cand
        except OSError:
            continue
    return None


def settings_path() -> Path:
    return paths.data_dir() / SETTINGS_FILE


def load_settings(path: Path | None = None) -> Settings:
    path = path or settings_path()
    if not path.exists():
        return Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Settings.from_dict(data)
    except (OSError, ValueError, TypeError):
        log.exception("Ajustes ilegibles; se usarán valores por defecto")
        # Conservar el archivo dañado para diagnóstico en lugar de sobrescribirlo.
        try:
            path.replace(path.with_suffix(".corrupt.json"))
        except OSError:
            pass
        return Settings()


def replace_with_retry(src: str | Path, dst: str | Path, timeout: float = 5.0) -> None:
    """``os.replace`` tolerante a bloqueos transitorios de Windows.

    En Windows, reemplazar un archivo que otro hilo o proceso tiene abierto para
    lectura (la interfaz leyendo ``manifest.json``, un antivirus, el indexador)
    falla con «Acceso denegado» (WinError 5/32). El bloqueo dura milisegundos,
    así que se reintenta con espera creciente en lugar de abortar el trabajo.
    """
    deadline = time.monotonic() + timeout
    delay = 0.01
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.25)


def read_text_with_retry(path: Path, timeout: float = 3.0) -> str:
    """Lectura tolerante al breve bloqueo de Windows durante un reemplazo."""
    deadline = time.monotonic() + timeout
    delay = 0.01
    while True:
        try:
            return Path(path).read_text(encoding="utf-8")
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.2)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_settings(settings: Settings, path: Path | None = None) -> None:
    atomic_write_text(path or settings_path(), json.dumps(settings.to_dict(), indent=2, ensure_ascii=False))
