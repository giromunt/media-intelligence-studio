"""Localización de herramientas externas.

Orden de búsqueda para cada herramienta:
1. Ruta indicada en Ajustes.
2. PATH del sistema.
3. Búsqueda acotada (solo lectura) en la carpeta raíz de herramientas, por
   defecto la carpeta padre de la aplicación (``D:\\Whisper``).
"""

from __future__ import annotations

import functools
import importlib.util
import os
import shutil
import sys
from pathlib import Path

from mis.core.config import Settings
from mis.core.process import IS_WINDOWS

EXE = ".exe" if IS_WINDOWS else ""
_SKIP_DIRS = {".git", "node_modules", "__pycache__", "site-packages", "Lib", "lib", "workspace", "jobs"}


def _exists(p: str | Path | None) -> Path | None:
    if not p:
        return None
    path = Path(p)
    return path if path.is_file() else None


@functools.lru_cache(maxsize=32)
def _search(root: str, filename: str, max_depth: int = 4) -> str | None:
    base = Path(root)
    if not base.is_dir():
        return None
    base_depth = len(base.parts)
    try:
        for dirpath, dirnames, filenames in os.walk(base):
            depth = len(Path(dirpath).parts) - base_depth
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")] if depth < max_depth else []
            if filename in filenames:
                return str(Path(dirpath) / filename)
    except OSError:
        return None
    return None


def clear_cache() -> None:
    _search.cache_clear()


def find_ffmpeg(settings: Settings) -> Path | None:
    return (
        _exists(settings.ffmpeg_path)
        or _exists(shutil.which("ffmpeg"))
        or _exists(_search(str(settings.search_root()), "ffmpeg" + EXE))
    )


def find_ffprobe(settings: Settings) -> Path | None:
    found = _exists(settings.ffprobe_path)
    if found:
        return found
    ff = find_ffmpeg(settings)
    if ff:
        sibling = ff.with_name("ffprobe" + EXE)
        if sibling.is_file():
            return sibling
    return _exists(shutil.which("ffprobe")) or _exists(_search(str(settings.search_root()), "ffprobe" + EXE))


def console_python() -> str:
    """Intérprete de la app, preferiendo python.exe a pythonw.exe para subprocesos."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        alt = exe.with_name("python.exe")
        if alt.exists():
            return str(alt)
    return str(exe)


WORKER_DIR = Path(__file__).with_name("worker")
WORKER_SCRIPTS = {"whisper": "whisper_worker.py", "diarize": "diarize_worker.py", "laughs": "laugh_worker.py"}


def is_frozen() -> bool:
    """True en la versión instalada (empaquetada con PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def repair_hint() -> str:
    """Cómo reponer un componente que falta, según cómo esté instalada la aplicación."""
    if is_frozen():
        return "Vuelve a instalar la aplicación (o actualízala en Ajustes › General)."
    return "Ejecuta Actualizar.bat."


def ytdlp_update_hint() -> str:
    if is_frozen():
        return "Actualiza yt-dlp en Ajustes › Herramientas › «Actualizar yt-dlp»."
    return "Actualiza yt-dlp con Actualizar.bat."


def worker_exe() -> Path:
    """Ejecutable de consola que acompaña a la app instalada (procesos auxiliares)."""
    return Path(sys.executable).with_name("mis-worker.exe" if sys.platform == "win32" else "mis-worker")


def app_worker_command(name: str) -> list[str]:
    """Orden para lanzar un proceso auxiliar de la aplicación (``whisper``, ``diarize``, ``python-c`` …).

    Con el código fuente se usa el intérprete de la app y el script del worker; en
    la versión instalada, ``mis-worker.exe <nombre>`` (no hay intérprete suelto).
    """
    if is_frozen():
        return [str(worker_exe()), name]
    script = WORKER_SCRIPTS.get(name)
    if script is None:
        raise KeyError(name)
    return [console_python(), "-u", str(WORKER_DIR / script)]


def updated_ytdlp() -> Path | None:
    """yt-dlp.exe descargado por «Actualizar yt-dlp» (versión instalada)."""
    from mis.core import paths

    p = paths.data_dir() / "bin" / ("yt-dlp.exe" if IS_WINDOWS else "yt-dlp")
    return p if p.is_file() else None


def ytdlp_command(settings: Settings) -> list[str] | None:
    if settings.ytdlp_path and Path(settings.ytdlp_path).is_file():
        return [settings.ytdlp_path]
    if is_frozen():
        upd = updated_ytdlp()
        return [str(upd)] if upd else [str(worker_exe()), "yt-dlp"]
    if importlib.util.find_spec("yt_dlp") is not None:
        return [console_python(), "-m", "yt_dlp"]
    found = shutil.which("yt-dlp")
    return [found] if found else None


def bundle_dir() -> Path:
    """Recursos incluidos en la versión instalada (carpeta _internal de PyInstaller)."""
    return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))


def find_deno() -> Path | None:
    if is_frozen():
        p = bundle_dir() / "deno" / ("deno.exe" if IS_WINDOWS else "deno")
        if p.is_file():
            return p
    try:
        import deno  # type: ignore

        p = Path(deno.find_deno_bin())
        if p.is_file():
            return p
    except Exception:
        pass
    return _exists(shutil.which("deno"))


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def whisper_python_candidates(settings: Settings) -> list[Path]:
    cands: list[Path] = []
    if settings.whisper_python:
        cands.append(Path(settings.whisper_python))
    root = settings.search_root()
    for name in (".venv", "venv", "env"):
        cands.append(_venv_python(root / name))
    cands.append(Path(console_python()))
    seen: list[Path] = []
    for c in cands:
        if c.is_file() and c not in seen:
            seen.append(c)
    return seen


def whisper_python(settings: Settings) -> Path | None:
    """Primer candidato existente. La comprobación de que Whisper está
    instalado se hace en el diagnóstico (es lenta: importa torch)."""
    cands = whisper_python_candidates(settings)
    return cands[0] if cands else None


def default_whisper_cache() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    return Path(xdg) / "whisper" if xdg else Path.home() / ".cache" / "whisper"


def whisper_model_dir(settings: Settings, model: str | None = None) -> str:
    """Carpeta de modelos efectiva.

    Si no se ha configurado, se busca un ``<modelo>.pt`` de openai-whisper dentro
    de la carpeta raíz de herramientas (p. ej. D:\\Whisper\\models\\medium.pt) y,
    si no aparece, se deja vacía para que el motor use su caché por defecto.
    """
    if settings.whisper_model_dir:
        return settings.whisper_model_dir
    name = model or settings.whisper_model
    if (default_whisper_cache() / f"{name}.pt").is_file():
        return ""
    found = _search(str(settings.search_root()), f"{name}.pt")
    return str(Path(found).parent) if found else ""
