"""Operaciones con FFmpeg/ffprobe: análisis, extracción de audio y subtitulado."""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis.core import languages
from mis.core.cancel import CancelToken
from mis.core.config import Settings, replace_with_retry
from mis.core.errors import DependencyError, ExportError, MISError
from mis.core.process import run_process, run_quick
from mis.engines import tools

log = logging.getLogger(__name__)

ProgressCb = Callable[[float | None, str], None]

# Códecs que pueden ir en MP4 sin recodificar y que Windows reproduce bien.
MP4_AUDIO_COPY = {"aac", "mp3", "alac", "ac3", "eac3"}
MP4_VIDEO_COPY = {"h264", "hevc", "mpeg4", "av1", "vp9"}


@dataclass
class FFmpegTools:
    ffmpeg: Path
    ffprobe: Path

    @classmethod
    def from_settings(cls, settings: Settings) -> "FFmpegTools":
        ff = tools.find_ffmpeg(settings)
        fp = tools.find_ffprobe(settings)
        if not ff or not fp:
            missing = " y ".join(n for n, p in (("FFmpeg", ff), ("ffprobe", fp)) if not p)
            raise DependencyError(
                f"No se encuentra {missing}.",
                hint="Indica la ruta de ffmpeg.exe en Ajustes › Herramientas "
                "(por ejemplo, la carpeta bin de FFmpeg dentro de D:\\Whisper).",
            )
        return cls(ff, fp)

    def version(self) -> str:
        res = run_quick([self.ffmpeg, "-hide_banner", "-version"])
        return res.stdout_tail[0] if res.ok and res.stdout_tail else ""


# ---------------------------------------------------------------------------
# Análisis
# ---------------------------------------------------------------------------


def probe(t: FFmpegTools, media: Path) -> dict:
    res = run_quick(
        [t.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", media],
        timeout=60,
    )
    if not res.ok:
        raise MISError(
            "No se ha podido analizar el archivo multimedia.",
            hint="Comprueba que el archivo existe, no está dañado y es un formato de audio o vídeo.",
            detail=res.stderr_text(),
        )
    data = json.loads("\n".join(res.stdout_tail) or "{}")
    return summarize_probe(data)


def summarize_probe(data: dict) -> dict:
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    video = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    try:
        duration = float(fmt.get("duration") or 0)
    except ValueError:
        duration = 0.0
    info = {
        "duration": duration,
        "format_name": fmt.get("format_name", ""),
        "size_bytes": int(fmt.get("size") or 0),
        "has_video": bool(video),
        "has_audio": bool(audio),
        "subtitle_streams": len(subs),
    }
    if video:
        v = video[0]
        info.update(
            video_codec=v.get("codec_name"),
            width=v.get("width"),
            height=v.get("height"),
            fps=v.get("avg_frame_rate"),
        )
    if audio:
        a = audio[0]
        info.update(audio_codec=a.get("codec_name"), sample_rate=a.get("sample_rate"), channels=a.get("channels"))
    return info


# ---------------------------------------------------------------------------
# Progreso (-progress pipe:1)
# ---------------------------------------------------------------------------


class _ProgressParser:
    def __init__(self, duration: float, cb: ProgressCb | None, label: str) -> None:
        self.duration = duration
        self.cb = cb
        self.label = label

    def __call__(self, line: str) -> None:
        if not self.cb or "=" not in line:
            return
        key, _, value = line.partition("=")
        if key in ("out_time_us", "out_time_ms") and value.strip().isdigit():
            # Pese al nombre, out_time_ms también está en microsegundos.
            secs = int(value) / 1_000_000
            if self.duration > 0:
                self.cb(min(1.0, secs / self.duration), self.label)
            else:
                self.cb(None, self.label)
        elif key == "progress" and value.strip() == "end":
            self.cb(1.0, self.label)


def _fail(what: str, res, hint: str = "") -> ExportError:
    tail = res.stderr_text()
    if "Permission denied" in tail or "Access is denied" in tail:
        hint = "No hay permiso de escritura en la carpeta de destino. Elige otra carpeta de trabajo en Ajustes."
    elif "No space left" in tail:
        hint = "No queda espacio en disco."
    return ExportError(what, hint=hint or "Consulta el registro del trabajo para ver el detalle de FFmpeg.", detail=tail)


# ---------------------------------------------------------------------------
# Miniatura
# ---------------------------------------------------------------------------


def extract_thumbnail(t: FFmpegTools, media: Path, dest: Path, duration: float, width: int = 480) -> Path | None:
    """Fotograma representativo (15 % del vídeo, máx. 30 s) para la interfaz. No es crítico."""
    at = max(0.0, min(duration * 0.15, 30.0)) if duration else 1.0
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    res = run_quick(
        [t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", f"{at:.2f}", "-i", media, "-frames:v", "1",
         "-vf", f"scale={width}:-2", "-q:v", "3", tmp],
        timeout=60,
    )
    if not res.ok or not tmp.exists():
        tmp.unlink(missing_ok=True)
        return None
    replace_with_retry(tmp, dest)
    return dest


# ---------------------------------------------------------------------------
# Audio para Whisper
# ---------------------------------------------------------------------------


def extract_audio(
    t: FFmpegTools,
    media: Path,
    dest: Path,
    duration: float,
    cancel: CancelToken | None = None,
    progress: ProgressCb | None = None,
) -> Path:
    """WAV mono 16 kHz PCM, el formato que espera Whisper."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    args = [
        t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", media,
        "-vn", "-sn", "-dn", "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        "-progress", "pipe:1", "-nostats", "-f", "wav", tmp,
    ]
    res = run_process(args, on_stdout=_ProgressParser(duration, progress, "Extrayendo audio"), cancel=cancel)
    if not res.ok:
        tmp.unlink(missing_ok=True)
        if "matches no streams" in res.stderr_text():
            raise ExportError("El archivo no contiene ninguna pista de audio.", hint="Elige un vídeo con sonido.")
        raise _fail("No se ha podido extraer el audio.", res)
    replace_with_retry(tmp, dest)
    return dest


# ---------------------------------------------------------------------------
# Subtítulos incrustados (burn-in)
# ---------------------------------------------------------------------------


def _ass_color(hex_color: str, alpha: int = 0) -> str:
    """#RRGGBB -> &HAABBGGRR (formato ASS)."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def build_force_style(settings: Settings) -> str:
    parts = [
        f"FontName={settings.burn_font.replace(',', ' ').replace(chr(39), '')}",
        f"FontSize={int(settings.burn_font_size)}",
        f"PrimaryColour={_ass_color(settings.burn_primary_color)}",
        f"OutlineColour={_ass_color(settings.burn_outline_color)}",
        f"MarginV={int(settings.burn_margin_v)}",
    ]
    if settings.burn_box_background:
        parts += ["BorderStyle=3", f"BackColour={_ass_color(settings.burn_outline_color, 0x60)}", "Outline=1", "Shadow=0"]
    else:
        parts += ["BorderStyle=1", f"Outline={int(settings.burn_outline)}", "Shadow=0"]
    return ",".join(parts)


def burn_subtitles(
    t: FFmpegTools,
    settings: Settings,
    video: Path,
    srt: Path,
    dest: Path,
    duration: float,
    audio_codec: str | None,
    cancel: CancelToken | None = None,
    progress: ProgressCb | None = None,
) -> Path:
    """Incrusta los subtítulos en la imagen. Requiere recodificar el vídeo.

    El filtro ``subtitles`` interpreta ``:``, ``\\`` y ``'`` de la ruta, algo muy
    problemático con rutas de Windows (``C:\\...``). Para evitarlo se copia el SRT
    con un nombre ASCII sencillo y FFmpeg se ejecuta con esa carpeta como
    directorio de trabajo, de modo que el filtro solo ve ``burn.srt``.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = dest.parent / ".burn_tmp"
    work.mkdir(exist_ok=True)
    local_srt = work / "burn.srt"
    shutil.copyfile(srt, local_srt)
    tmp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    vf = f"subtitles=burn.srt:charenc=UTF-8:force_style='{build_force_style(settings)}'"
    audio_args = ["-c:a", "copy"] if (audio_codec or "") in MP4_AUDIO_COPY else ["-c:a", "aac", "-b:a", "192k"]
    args = [
        t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", video.resolve(),
        "-map", "0:v:0", "-map", "0:a?", "-vf", vf,
        "-c:v", "libx264", "-preset", settings.burn_preset, "-crf", str(int(settings.burn_crf)),
        "-pix_fmt", "yuv420p", *audio_args, "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats", tmp.resolve(),
    ]
    try:
        res = run_process(
            args, cwd=work, on_stdout=_ProgressParser(duration, progress, "Incrustando subtítulos"), cancel=cancel
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not res.ok:
        tmp.unlink(missing_ok=True)
        hint = ""
        if "No such filter: 'subtitles'" in res.stderr_text():
            hint = "Tu FFmpeg no incluye libass. Instala una compilación «full» de FFmpeg (p. ej. gyan.dev)."
        raise _fail("No se ha podido generar el vídeo con subtítulos incrustados.", res, hint)
    replace_with_retry(tmp, dest)
    return dest


# ---------------------------------------------------------------------------
# Subtítulos seleccionables (soft subs, sin recodificar vídeo)
# ---------------------------------------------------------------------------


@dataclass
class SubtitleTrack:
    path: Path
    language: str | None
    title: str
    default: bool = False


def mux_soft_subtitles(
    t: FFmpegTools,
    video: Path,
    tracks: list[SubtitleTrack],
    dest: Path,
    duration: float,
    video_codec: str | None,
    audio_codec: str | None,
    container: str = "mp4",
    cancel: CancelToken | None = None,
    progress: ProgressCb | None = None,
) -> Path:
    """Añade pistas de subtítulos seleccionables copiando vídeo (sin pérdida).

    - MP4: pistas ``mov_text`` (compatibles con el reproductor de Windows, VLC, etc.).
    - MKV: pistas SRT; admite cualquier códec de vídeo y audio.
    """
    if not tracks:
        raise ExportError("No hay subtítulos para añadir al vídeo.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    args: list = [t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", video]
    for tr in tracks:
        args += ["-sub_charenc", "UTF-8", "-i", tr.path]
    args += ["-map", "0:v?", "-map", "0:a?"]
    for i in range(len(tracks)):
        args += ["-map", f"{i + 1}:0"]
    if container == "mp4":
        vcodec_ok = (video_codec or "h264") in MP4_VIDEO_COPY
        args += ["-c:v", "copy" if vcodec_ok else "libx264"]
        args += ["-c:a", "copy"] if (audio_codec or "") in MP4_AUDIO_COPY else ["-c:a", "aac", "-b:a", "192k"]
        args += ["-c:s", "mov_text", "-movflags", "+faststart"]
    else:
        args += ["-c:v", "copy", "-c:a", "copy", "-c:s", "srt"]
    for i, tr in enumerate(tracks):
        args += [
            f"-metadata:s:s:{i}", f"language={languages.iso639_2(tr.language)}",
            f"-metadata:s:s:{i}", f"title={tr.title}",
            f"-disposition:s:{i}", "default" if tr.default else "0",
        ]
    args += ["-progress", "pipe:1", "-nostats", tmp]
    res = run_process(args, on_stdout=_ProgressParser(duration, progress, "Añadiendo pistas de subtítulos"), cancel=cancel)
    if not res.ok:
        tmp.unlink(missing_ok=True)
        hint = ""
        if container == "mp4" and ("codec not currently supported in container" in res.stderr_text()):
            hint = "El contenedor MP4 no admite alguno de los códecs. Elige MKV en las opciones del trabajo."
        raise _fail("No se ha podido crear el vídeo con subtítulos seleccionables.", res, hint)
    replace_with_retry(tmp, dest)
    return dest


def list_streams(t: FFmpegTools, media: Path) -> list[dict]:
    """Utilidad de verificación: devuelve los streams del archivo resultante."""
    res = run_quick([t.ffprobe, "-v", "error", "-print_format", "json", "-show_streams", media], timeout=60)
    if not res.ok:
        return []
    return json.loads("\n".join(res.stdout_tail) or "{}").get("streams", [])
