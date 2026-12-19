"""Descargas explícitas (modelos, herramientas) con verificación SHA-256.

Solo se usan cuando el usuario lo pide. Se escribe en ``<destino>.part`` y se
renombra al final: un corte o una cancelación nunca dejan un archivo a medias.
"""

from __future__ import annotations
from mis.i18n import tr

import hashlib
import time
import logging
import urllib.request
from pathlib import Path
from typing import Callable

from mis.core import net, pause
from mis.core.cancel import CancelToken
from mis.core.config import replace_with_retry
from mis.core.errors import CancelledError, MISError

USER_AGENT = "MediaIntelligenceStudio"
log = logging.getLogger(__name__)


def download(url: str, dest: Path, sha256: str | None = None, cancel: CancelToken | None = None,
             progress: Callable[[float | None, str], None] | None = None, label: str = "",
             headers: dict | None = None, timeout: float = 60, attempts: int = 4) -> Path:
    """Descarga a ``dest.part`` y renombra solo si está completa.

    Si el servidor corta la conexión antes de tiempo (pasó con iVoox: un mp3 de 3 h 22 min
    se quedó en 12 min y se dio por bueno), se reanuda desde donde se quedó con ``Range``
    hasta ``attempts`` veces. Si aun así faltan bytes, es un error, nunca un archivo corto.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    part.unlink(missing_ok=True)
    h = hashlib.sha256()
    done = 0
    total = 0
    name = label or dest.name
    try:
        for attempt in range(1, attempts + 1):
            hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
            if done:
                hdrs["Range"] = f"bytes={done}-"
            req = urllib.request.Request(url, headers=hdrs)
            try:
                with net.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", 200)
                    if done and status != 206:  # el servidor no reanuda: empezar de cero
                        done, h = 0, hashlib.sha256()
                        part.unlink(missing_ok=True)
                    length = int(resp.headers.get("Content-Length") or 0)
                    if not total:
                        total = done + length if length else 0
                    with open(part, "ab" if done else "wb") as fh:
                        while True:
                            pause.wait_if_paused(cancel)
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
                                         tr("Descargando {v} · {v2:.1f}", v = name, v2 = done / 1e6) + (tr(" de {v:.1f} MB", v = total / 1e6) if total else " MB"))
            except OSError as exc:
                if attempt == attempts:
                    raise
                log.warning("Descarga cortada (%s), reintento %s: %s", type(exc).__name__, attempt, url)
                time.sleep(min(2 * attempt, 6))
                continue
            if not total or done >= total:
                break
            log.warning("Descarga incompleta (%s de %s bytes), reintento %s: %s", done, total, attempt, url)
            time.sleep(min(2 * attempt, 6))
        if total and done < total:
            part.unlink(missing_ok=True)
            raise MISError(tr("La descarga de {v} se ha cortado antes de terminar.", v = name),
                           hint=tr("Puede ser un corte de conexión; vuelve a intentarlo."),
                           detail=f"{url}: {done} de {total} bytes")
    except CancelledError:
        part.unlink(missing_ok=True)
        raise
    except OSError as exc:
        part.unlink(missing_ok=True)
        log.warning("Descarga fallida de %s: %s: %s", url, type(exc).__name__, exc)
        raise MISError(tr("No se ha podido descargar {v}.", v = name),
                       hint=tr("Comprueba la conexión a Internet y vuelve a intentarlo."), detail=f"{url}: {exc}") from exc
    if sha256 and h.hexdigest() != sha256.lower():
        part.unlink(missing_ok=True)
        raise MISError(tr("La descarga de {v} no coincide con la esperada y se ha descartado.", v = name),
                       hint=tr("Puede ser un corte de conexión; vuelve a intentarlo."),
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
