"""Descarga de vídeos mediante yt-dlp (YouTube, X y otros sitios compatibles).

yt-dlp se ejecuta como proceso independiente: así la descarga puede cancelarse
de forma fiable y un fallo del extractor nunca afecta a la aplicación.
No se implementa ningún mecanismo para eludir DRM ni restricciones de acceso.
"""

from __future__ import annotations
from mis.i18n import tr

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.errors import DependencyError, DownloadError
from mis.core.process import run_process
from mis.engines import tools

log = logging.getLogger(__name__)

ProgressCb = Callable[[float | None, str], None]

PROGRESS_PREFIX = "MISPROG|"
FILE_PREFIX = "MISFILE|"

SUPPORTED_HOSTS = {
    "youtube.com": "YouTube",
    "youtu.be": "YouTube",
    "x.com": "X",
    "twitter.com": "X",
}

QUALITY_FORMATS = {
    "best": "bv*+ba/b",
    "1080": "bv*[height<=1080]+ba/b[height<=1080]/b",
    "720": "bv*[height<=720]+ba/b[height<=720]/b",
    "480": "bv*[height<=480]+ba/b[height<=480]/b",
    "audio": "ba/b",
}

QUALITY_LABELS = {
    "best": "Máxima disponible",
    "1080": "Hasta 1080p",
    "720": "Hasta 720p",
    "480": "Hasta 480p",
    "audio": "Solo audio",
}


def validate_url(url: str) -> str:
    url = (url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise DownloadError(
            tr("La dirección no es un enlace web válido."),
            hint=tr("Copia la URL completa del vídeo, empezando por https://"),
        )
    return url


def site_name(url: str) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    for domain, name in SUPPORTED_HOSTS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return None


@dataclass
class DownloadResult:
    path: Path
    metadata: dict


# Errores habituales de yt-dlp -> explicación accionable.
_ERROR_PATTERNS: list[tuple[str, str, str]] = [
    (r"Private video|This video is private", "El vídeo es privado.", "Solo puede descargarse si tienes acceso."),
    (
        r"Sign in to confirm your age|age-restricted|inappropriate for some users",
        "El vídeo tiene restricción de edad y exige iniciar sesión.",
        "Si tienes acceso legítimo, puedes indicar en Ajustes › Descargas el navegador donde has iniciado sesión.",
    ),
    (
        r"Sign in to confirm you.re not a bot|confirm you are not a bot",
        "YouTube pide verificar que no eres un robot.",
        "Prueba más tarde o usa las cookies del navegador en el que has iniciado sesión (Ajustes › Descargas).",
    ),
    (r"members-only|Join this channel", "El vídeo es exclusivo para miembros del canal.", "No puede descargarse sin ese acceso."),
    (
        r"Video unavailable|This video is unavailable|has been removed|does not exist|404",
        "El vídeo no está disponible (eliminado, oculto o inexistente).",
        "Comprueba el enlace en el navegador.",
    ),
    (r"not available in your country|geo.?restrict", "El vídeo no está disponible en tu país.", ""),
    (r"Unsupported URL", "yt-dlp no reconoce este sitio o enlace.", "Comprueba que es la URL de un vídeo concreto."),
    (
        r"No video could be found in this tweet|No video formats found",
        "No se ha encontrado ningún vídeo en esa publicación.",
        "Asegúrate de que la publicación contiene un vídeo (no solo una imagen o un enlace).",
    ),
    (
        r"(?i)log ?in|authentication|NSFW|protected",
        "El sitio exige iniciar sesión para acceder a este contenido.",
        "Si tienes acceso legítimo, configura las cookies del navegador en Ajustes › Descargas.",
    ),
    (r"DRM", "El contenido está protegido con DRM.", "La aplicación no elude protecciones DRM."),
    (r"Requested format is not available", "La calidad pedida no está disponible.", "Prueba con «Máxima disponible»."),
    (
        r"(?i)JavaScript runtime|n challenge|nsig extraction failed|Signature extraction failed",
        "yt-dlp no ha podido resolver la protección de YouTube.",
        "__YTDLP_UPDATE__ Comprueba también en Diagnóstico que Deno está disponible.",
    ),
    (r"HTTP Error 429|Too Many Requests", "El sitio limita temporalmente las descargas (demasiadas peticiones).", "Espera unos minutos."),
    (
        r"(?i)Unable to download (webpage|API page)|Unable to connect to proxy|Network is unreachable|Name or service not known|getaddrinfo failed|timed out|Connection refused",
        "No hay conexión con el sitio web.",
        "Comprueba la conexión a Internet.",
    ),
    (r"ffmpeg (is )?not (installed|found)", "yt-dlp necesita FFmpeg para unir audio y vídeo.", "Revisa FFmpeg en Diagnóstico."),
]


def section_args(start: float, end: float | None, exact: bool) -> list[str]:
    """Argumentos de yt-dlp para descargar solo un tramo (útil para pruebas)."""
    args = ["--download-sections", f"*{start:.3f}-{'inf' if end is None else f'{end:.3f}'}"]
    return args + (["--force-keyframes-at-cuts"] if exact else [])


def explain_error(stderr: str) -> DownloadError:
    errors = [ln for ln in stderr.splitlines() if "ERROR" in ln] or stderr.splitlines()[-3:]
    text = "\n".join(errors)
    for pattern, message, hint in _ERROR_PATTERNS:
        if re.search(pattern, text):
            return DownloadError(message, hint=hint.replace("__YTDLP_UPDATE__", tools.ytdlp_update_hint()),
                                 detail=stderr[-4000:])
    first = errors[0].replace("ERROR:", "").strip() if errors else "Error desconocido"
    return DownloadError(
        tr("yt-dlp no ha podido descargar el vídeo."),
        hint=tr("Detalle: ") + first[:300] + tr(" — Si el sitio ha cambiado: ") + tools.ytdlp_update_hint(),
        detail=stderr[-4000:],
    )


class Downloader:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        cmd = tools.ytdlp_command(settings)
        if not cmd:
            raise DependencyError(
                tr("yt-dlp no está instalado."),
                hint=tr("Ejecuta Instalar.bat de nuevo o indica la ruta de yt-dlp.exe en Ajustes › Herramientas."),
            )
        self.cmd = cmd
        self.version = _ytdlp_version(cmd)
        self.ffmpeg = tools.find_ffmpeg(settings)
        self.deno = tools.find_deno()

    def _common_args(self) -> list[str]:
        args = ["--no-playlist", "--no-color", "--ignore-config", "--encoding", "utf-8"]
        if self.ffmpeg:
            args += ["--ffmpeg-location", str(self.ffmpeg.parent)]
        if self.deno:
            args += ["--js-runtimes", f"deno:{self.deno}"]
        if self.settings.cookies_from_browser:
            args += ["--cookies-from-browser", self.settings.cookies_from_browser]
        return args

    def fetch_metadata(self, url: str, cancel: CancelToken | None = None) -> dict:
        url = validate_url(url)
        out: list[str] = []
        res = run_process(
            [*self.cmd, *self._common_args(), "--dump-single-json", "--skip-download", "--", url],
            on_stdout=out.append,
            cancel=cancel,
            tail=40,
            tool_name="yt-dlp",
        )
        if not res.ok:
            raise explain_error(res.stderr_text())
        try:
            data = json.loads("\n".join(out))
        except ValueError as exc:
            raise DownloadError(tr("Respuesta inesperada de yt-dlp."), detail="\n".join(out)[-2000:]) from exc
        return slim_metadata(data)

    def download(
        self,
        url: str,
        dest_dir: Path,
        quality: str = "1080",
        cancel: CancelToken | None = None,
        progress: ProgressCb | None = None,
        section: tuple[float, float | None] | None = None,
        exact_cuts: bool = True,
    ) -> DownloadResult:
        url = validate_url(url)
        dest_dir.mkdir(parents=True, exist_ok=True)
        meta = self.fetch_metadata(url, cancel)
        fmt = QUALITY_FORMATS.get(quality, QUALITY_FORMATS["1080"])
        template = str(dest_dir / "%(title).80B [%(id)s].%(ext)s")
        args = [
            *self.cmd,
            *self._common_args(),
            "-f", fmt,
            "--windows-filenames",
            "--trim-filenames", "150",
            "--continue",
            "--newline",
            "--progress",
            "--progress-template",
            "download:" + PROGRESS_PREFIX
            + "%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s"
            + "|%(progress.speed)s|%(progress.eta)s|%(info.format_id)s",
            "--print", "after_move:" + FILE_PREFIX + "%(filepath)s",
            "--no-simulate",
            "-o", template,
        ]
        if section is not None:
            args += section_args(section[0], section[1], exact_cuts)
        if quality == "audio":
            args += ["-x", "--audio-format", "m4a"]
        else:
            args += ["--merge-output-format", "mp4"]
        args += ["--", url]

        final: list[str] = []
        parts_seen: list[str] = []

        def on_out(line: str) -> None:
            if line.startswith(FILE_PREFIX):
                final.append(line[len(FILE_PREFIX):].strip())
            elif line.startswith(PROGRESS_PREFIX) and progress:
                frac, text = parse_progress(line[len(PROGRESS_PREFIX):], parts_seen)
                progress(frac, text)

        res = run_process([*args], on_stdout=on_out, cancel=cancel, tool_name="yt-dlp")
        if not res.ok:
            raise explain_error(res.stderr_text())
        if not final or not Path(final[-1]).is_file():
            raise DownloadError(
                tr("La descarga terminó pero no se encuentra el archivo resultante."),
                detail=res.stderr_text(),
            )
        return DownloadResult(Path(final[-1]), meta)


def _ytdlp_version(cmd: list[str]) -> str:
    if len(cmd) > 1 and cmd[-1] == "yt_dlp":
        try:
            from importlib.metadata import version

            return version("yt-dlp")
        except Exception:
            return ""
    return ""


def _num(text: str) -> float | None:
    try:
        v = float(text)
        return v if v >= 0 else None
    except (TypeError, ValueError):
        return None


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


def parse_progress(payload: str, parts_seen: list[str] | None = None) -> tuple[float | None, str]:
    """Interpreta la línea de progreso emitida con nuestra plantilla."""
    fields = payload.split("|")
    while len(fields) < 6:
        fields.append("NA")
    done, total, estimate, speed, eta, fmt_id = fields[:6]
    d = _num(done)
    tot = _num(total) or _num(estimate)
    sp = _num(speed)
    et = _num(eta)
    label = "Descargando"
    if parts_seen is not None and fmt_id not in ("NA", ""):
        if fmt_id not in parts_seen:
            parts_seen.append(fmt_id)
        if len(parts_seen) > 1:
            label = f"Descargando parte {len(parts_seen)}"
    frac = (d / tot) if (d is not None and tot) else None
    bits = [label]
    if d is not None:
        bits.append(_fmt_bytes(d) + (f" de {_fmt_bytes(tot)}" if tot else ""))
    if sp:
        bits.append(f"{_fmt_bytes(sp)}/s")
    if et is not None:
        bits.append(f"quedan {int(et)} s")
    if frac is not None and not _num(total):
        bits.append("(tamaño estimado)")
    return (min(frac, 1.0) if frac is not None else None), " · ".join(bits)


def slim_metadata(data: dict) -> dict:
    keys = [
        "id", "title", "uploader", "channel", "upload_date", "duration", "webpage_url",
        "extractor_key", "description", "view_count", "language", "width", "height",
    ]
    meta = {k: data.get(k) for k in keys if data.get(k) is not None}
    if "description" in meta and isinstance(meta["description"], str):
        meta["description"] = meta["description"][:2000]
    subs = data.get("subtitles") or {}
    meta["available_subtitles"] = sorted(subs.keys())[:50]
    return meta
