"""Ubicaciones de la aplicación y utilidades de rutas seguras para Windows."""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from pathlib import Path

from mis import APP_ID


def app_root() -> Path:
    """Carpeta de la instalación (repositorio o carpeta del ejecutable)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # src/mis/core/paths.py -> raíz del repositorio
    return Path(__file__).resolve().parents[3]


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def data_dir() -> Path:
    """Ajustes y registros. Por defecto ``<app>/data`` (instalación portátil)."""
    override = os.environ.get("MIS_DATA_DIR")
    if override:
        p = Path(override)
        p.mkdir(parents=True, exist_ok=True)
        return p
    local = app_root() / "data"
    if _writable(local):
        return local
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    p = base / APP_ID
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_workspace() -> Path:
    return app_root() / "workspace"


def logs_dir() -> Path:
    p = data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_filename(name: str, max_len: int = 80, fallback: str = "media") -> str:
    """Nombre de archivo válido en Windows, conservando acentos y espacios."""
    name = unicodedata.normalize("NFC", name or "")
    name = _INVALID.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > max_len:
        name = name[:max_len].rstrip(" .")
    if not name or name.upper().split(".")[0] in _RESERVED:
        name = (name + "_" if name else "") + fallback
    return name


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False
