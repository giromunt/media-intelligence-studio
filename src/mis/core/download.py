"""Descargas explícitas (modelos, herramientas) con verificación SHA-256.

Solo se usan cuando el usuario lo pide. Se escribe en ``<destino>.part`` y se
renombra al final: un corte o una cancelación nunca dejan un archivo a medias.
"""

from __future__ import annotations

import hashlib
import logging
import urllib.request
from pathlib import Path
from typing import Callable

from mis.core import net
from mis.core.cancel import CancelToken
from mis.core.config import replace_with_retry
from mis.core.errors import CancelledError, MISError

USER_AGENT = "MediaIntelligenceStudio"
log = logging.getLogger(__name__)


def download(url: str, dest: Path, sha256: str | None = None, cancel: CancelToken | None = None,
             progress: Callable[[float | None, str], None] | None = None, label: str = "",
             headers: dict | None = None, timeout: float = 60) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with net.urlopen(req, timeout=timeout) as resp, open(part, "wb") as fh:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if cancel is not None and cancel.cancelled:
                    raise CancelledError()
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                fh.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done / total if total else None,
                             f"Descargando {label or dest.name} · {done / 1e6:.1f}" + (f" de {total / 1e6:.1f} MB" if total else " MB"))
    except CancelledError:
        part.unlink(missing_ok=True)
        raise
    except OSError as exc:
        part.unlink(missing_ok=True)
        log.warning("Descarga fallida de %s: %s: %s", url, type(exc).__name__, exc)
        raise MISError(f"No se ha podido descargar {label or dest.name}.",
                       hint="Comprueba la conexión a Internet y vuelve a intentarlo.", detail=f"{url}: {exc}") from exc
    if sha256 and h.hexdigest() != sha256.lower():
        part.unlink(missing_ok=True)
        raise MISError(f"La descarga de {label or dest.name} no coincide con la esperada y se ha descartado.",
                       hint="Puede ser un corte de conexión; vuelve a intentarlo.",
                       detail=f"SHA-256 {h.hexdigest()} ≠ {sha256}")
    replace_with_retry(part, dest)
    return dest


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()



__all__ = ["download", "sha256_file", "USER_AGENT"]
