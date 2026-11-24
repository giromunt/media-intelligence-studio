"""Comprobar archivos sin bloquear la interfaz.

En Windows, mirar si existe un archivo de una unidad de red desconectada (una
unidad asignada a un NAS dormido, una ruta ``\\\\servidor\\…``) puede dejar el
programa parado mucho tiempo esperando a la red. La interfaz nunca debe hacerlo
directamente: estas funciones lo hacen en un hilo aparte con un tiempo máximo y
recuerdan durante un rato las unidades que no responden.
"""

from __future__ import annotations

import logging
import ntpath
import os
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

DRIVE_REMOTE = 4
_down: dict[str, float] = {}  # raíz → momento en que dejó de responder
_lock = threading.Lock()
RETRY_AFTER = 60.0


def root_of(path: Path | str) -> str:
    p = str(path)
    if p.startswith(("\\\\", "//")):  # \\servidor\recurso\…
        parts = p.replace("/", "\\").lstrip("\\").split("\\")
        return "\\\\" + "\\".join(parts[:2]) + "\\"
    drive = ntpath.splitdrive(p)[0]
    return (drive + "\\") if drive else "/"


def is_remote(path: Path | str) -> bool:
    """Ruta en red: UNC o unidad asignada a una carpeta compartida (solo Windows)."""
    p = str(path)
    if p.startswith(("\\\\", "//")):
        return True
    if not sys.platform.startswith("win"):
        return False
    drive = os.path.splitdrive(p)[0]
    if not drive:
        return False
    try:
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == DRIVE_REMOTE
    except Exception:  # noqa: BLE001
        return False


def _remember_down(root: str) -> None:
    with _lock:
        if root not in _down:
            log.warning("La unidad %s no responde: se evita durante %.0f s", root, RETRY_AFTER)
        _down[root] = time.monotonic()


def recently_down(path: Path | str) -> bool:
    root = root_of(path)
    with _lock:
        t = _down.get(root)
        if t is None:
            return False
        if time.monotonic() - t > RETRY_AFTER:
            del _down[root]
            return False
        return True


def exists(path: Path | str | None, timeout: float = 1.5) -> bool | None:
    """``True``/``False`` si se sabe; ``None`` si la unidad no ha respondido a tiempo.

    Las rutas locales se comprueban directamente (es inmediato)."""
    if path is None:
        return False
    if not is_remote(path):
        try:
            return Path(path).exists()
        except OSError:
            return False
    if recently_down(path):
        return None
    result: list[bool] = []

    def check() -> None:
        try:
            result.append(Path(path).exists())
        except OSError:
            result.append(False)

    t = threading.Thread(target=check, name="comprobar-ruta", daemon=True)
    t.start()
    t.join(timeout)
    if not result:
        _remember_down(root_of(path))
        return None
    return result[0]


__all__ = ["exists", "is_remote", "recently_down", "root_of"]
