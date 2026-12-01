"""Actualizaciones de la aplicación desde las versiones publicadas en GitHub.

Solo se consulta GitHub cuando el usuario pulsa «Buscar actualizaciones» o si
ha activado la comprobación al abrir. Se envía únicamente la petición de la
última versión publicada (y el token, si el repositorio es privado); ningún
dato de vídeos, audios o textos.

El instalador descargado se verifica con su suma SHA-256 publicada junto a él
y se ejecuta en modo silencioso; al terminar vuelve a abrir la aplicación.
El token, si hace falta, se guarda en el Administrador de credenciales de
Windows (biblioteca ``keyring``), nunca en ``settings.json``.
"""

from __future__ import annotations
from mis.i18n import tr

import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis import __version__
from mis.core import net, paths
from mis.core.cancel import CancelToken
from mis.core.download import USER_AGENT, download
from mis.core.errors import MISError

REPO = "giromunt/media-intelligence-studio"
API = f"https://api.github.com/repos/{REPO}"
KEYRING_SERVICE = "MediaIntelligenceStudio-GitHub"
ASSET_RE = re.compile(r"^MediaIntelligenceStudio-Setup-(\d+\.\d+\.\d+)\.exe$")


def parse_version(text: str) -> tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


@dataclass
class Release:
    version: str
    tag: str
    notes: str
    url: str  # página de la versión
    asset_name: str
    asset_api: str  # /releases/assets/<id>
    asset_browser: str
    sha_api: str | None
    sha_browser: str | None
    size: int

    @property
    def newer(self) -> bool:
        return parse_version(self.version) > parse_version(__version__)


# --- token (repositorio privado) ------------------------------------------------------


def get_token() -> str | None:
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, "token") or None
    except Exception:  # noqa: BLE001 - sin almacén de credenciales: sin token
        return None


def set_token(token: str | None) -> bool:
    try:
        import keyring

        if token:
            keyring.set_password(KEYRING_SERVICE, "token", token.strip())
        else:
            try:
                keyring.delete_password(KEYRING_SERVICE, "token")
            except Exception:  # noqa: BLE001
                pass
        return True
    except Exception:  # noqa: BLE001
        return False


def _headers(token: str | None, accept: str = "application/vnd.github+json") -> dict:
    h = {"Accept": accept, "User-Agent": USER_AGENT, "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _get_json(url: str, token: str | None, timeout: float = 20) -> dict:
    req = urllib.request.Request(url, headers=_headers(token))
    try:
        with net.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise MISError(
                tr("No se encuentra ninguna versión publicada."),
                hint=tr("Si el repositorio es privado, añade un token de GitHub de solo lectura en Ajustes › General.")
                if not token else tr("Aún no se ha publicado ninguna versión instalable, o el token no da acceso."),
            ) from exc
        if exc.code in (401, 403):
            raise MISError(tr("GitHub ha rechazado la consulta."),
                           hint=tr("Revisa el token en Ajustes › General (puede haber caducado).")) from exc
        raise MISError(tr("No se ha podido consultar GitHub."), detail=tr("HTTP {code}", code = exc.code)) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise MISError(tr("No se ha podido consultar GitHub."), hint=tr("Comprueba la conexión a Internet."),
                       detail=str(exc)) from exc


def check(token: str | None = None) -> Release | None:
    """Última versión publicada con instalador, o None si no hay ninguna con instalador."""
    data = _get_json(f"{API}/releases/latest", token)
    assets = {a["name"]: a for a in data.get("assets", [])}
    for name, a in assets.items():
        m = ASSET_RE.match(name)
        if not m:
            continue
        sha = assets.get(name + ".sha256")
        return Release(
            version=m.group(1), tag=data.get("tag_name", ""), notes=(data.get("body") or "").strip(),
            url=data.get("html_url", ""), asset_name=name, asset_api=a["url"],
            asset_browser=a.get("browser_download_url", ""), size=int(a.get("size") or 0),
            sha_api=sha["url"] if sha else None, sha_browser=sha.get("browser_download_url") if sha else None,
        )
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _resolve(asset_api: str, token: str | None) -> str:
    """URL firmada de descarga de un recurso (sin reenviar el token a otro servidor)."""
    opener = urllib.request.build_opener(_NoRedirect, net.https_handler())
    req = urllib.request.Request(asset_api, headers=_headers(token, "application/octet-stream"))
    try:
        with opener.open(req, timeout=30) as r:  # sin redirección: el propio API sirve el archivo
            return r.geturl()
    except urllib.error.HTTPError as exc:
        loc = exc.headers.get("Location")
        if exc.code in (301, 302, 303, 307, 308) and loc:
            return loc
        raise MISError(tr("No se ha podido descargar la actualización."), detail=tr("HTTP {code}", code = exc.code)) from exc


def _fetch_text(rel_api: str | None, rel_browser: str | None, token: str | None) -> str:
    if token and rel_api:
        url = _resolve(rel_api, token)
    else:
        url = rel_browser or ""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with net.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def download_installer(rel: Release, token: str | None = None, cancel: CancelToken | None = None,
                       progress: Callable[[float | None, str], None] | None = None) -> Path:
    if not rel.sha_api and not rel.sha_browser:
        raise MISError(tr("La versión publicada no incluye la suma de verificación; no se instala por seguridad."))
    try:
        sha = _fetch_text(rel.sha_api, rel.sha_browser, token).split()[0].strip().lower()
    except (OSError, IndexError) as exc:
        raise MISError(tr("No se ha podido descargar la suma de verificación."), detail=str(exc)) from exc
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise MISError(tr("La suma de verificación publicada no es válida."))
    url = _resolve(rel.asset_api, token) if token else rel.asset_browser
    dest = paths.data_dir() / "updates" / rel.asset_name
    return download(url, dest, sha, cancel, progress, f"la versión {rel.version}")


def launch_installer(installer: Path) -> None:
    """Ejecuta el instalador en silencio; él cierra la app y la vuelve a abrir al terminar."""
    if sys.platform != "win32":
        raise MISError(tr("La instalación automática solo está disponible en Windows."))
    subprocess.Popen([str(installer), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     close_fds=True)


def can_self_update() -> bool:
    return paths.is_installed()


# --- yt-dlp (versión instalada) -------------------------------------------------------

YTDLP_BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"


def update_ytdlp(cancel: CancelToken | None = None,
                 progress: Callable[[float | None, str], None] | None = None) -> Path:
    """Descarga el último yt-dlp.exe oficial verificando SHA2-256SUMS (cuando YouTube cambia)."""
    name = "yt-dlp.exe" if sys.platform == "win32" else "yt-dlp"
    req = urllib.request.Request(YTDLP_BASE + "SHA2-256SUMS", headers={"User-Agent": USER_AGENT})
    try:
        with net.urlopen(req, timeout=30) as r:
            sums = r.read().decode("utf-8", "replace")
    except OSError as exc:
        raise MISError(tr("No se ha podido consultar la última versión de yt-dlp."),
                       hint=tr("Comprueba la conexión a Internet."), detail=str(exc)) from exc
    sha = next((ln.split()[0] for ln in sums.splitlines() if ln.split()[-1:] == [name]), None)
    if not sha:
        raise MISError(tr("No se encuentra la suma de verificación de yt-dlp."))
    dest = paths.data_dir() / "bin" / name
    download(YTDLP_BASE + name, dest, sha, cancel, progress, "yt-dlp")
    if sys.platform != "win32":
        dest.chmod(0o755)
    return dest
