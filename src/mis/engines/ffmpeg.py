"""Operaciones con FFmpeg/ffprobe: análisis, extracción de audio y subtitulado."""

from __future__ import annotations
from mis.i18n import tr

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
                tr("No se encuentra {missing}.", missing = missing),
                hint=tr("Indica la ruta de ffmpeg.exe en Ajustes › Herramientas "
                "(por ejemplo, la carpeta bin de FFmpeg dentro de D:\\Whisper)."),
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
            tr("No se ha podido analizar el archivo multimedia."),
            hint=tr("Comprueba que el archivo existe, no está dañado y es un formato de audio o vídeo."),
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
    return ExportError(what, hint=hint or tr("Consulta el registro del trabajo para ver el detalle de FFmpeg."), detail=tail)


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
            raise ExportError(tr("El archivo no contiene ninguna pista de audio."), hint=tr("Elige un vídeo con sonido."))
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
        f"Alignment={8 if settings.burn_position == 'top' else 2}",
    ]
    if settings.burn_box_background:
        parts += ["BorderStyle=3", f"BackColour={_ass_color(settings.burn_outline_color, 0x60)}", "Outline=1", "Shadow=0"]
    else:
        parts += ["BorderStyle=1", f"Outline={int(settings.burn_outline)}", "Shadow=0"]
    return ",".join(parts)


# ---------------------------------------------------------------------------
# Formatos de salida
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FormatSpec:
    label: str
    video_copy: frozenset  # códecs de vídeo que caben sin recodificar
    audio_copy: frozenset
    video_encode: tuple  # argumentos si hay que recodificar vídeo
    audio_encode: tuple
    subtitle_codec: str | None  # códec para pistas seleccionables
    extra: tuple = ()
    audio_only: bool = False


_X264 = ("-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p")
_VP9 = ("-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-deadline", "good", "-cpu-used", "4")

FORMATS: dict[str, FormatSpec] = {
    "mp4": FormatSpec("MP4 (H.264/AAC, compatible con todo)", frozenset({"h264", "hevc", "av1", "mpeg4"}),
                      frozenset({"aac", "mp3", "alac", "ac3", "eac3"}), _X264, ("-c:a", "aac", "-b:a", "192k"),
                      "mov_text", ("-movflags", "+faststart")),
    "mov": FormatSpec("MOV (QuickTime, para edición en Mac)", frozenset({"h264", "hevc", "mpeg4", "prores"}),
                      frozenset({"aac", "mp3", "alac", "pcm_s16le"}), _X264, ("-c:a", "aac", "-b:a", "192k"),
                      "mov_text", ("-movflags", "+faststart")),
    "mkv": FormatSpec("MKV (admite cualquier códec, sin recodificar)", frozenset({"*"}), frozenset({"*"}),
                      _X264, ("-c:a", "aac", "-b:a", "192k"), "srt"),
    "webm": FormatSpec("WebM (VP9/Opus, para la web)", frozenset({"vp8", "vp9", "av1"}), frozenset({"opus", "vorbis"}),
                       _VP9, ("-c:a", "libopus", "-b:a", "128k"), "webvtt"),
    "mp3": FormatSpec("MP3 (solo audio)", frozenset(), frozenset({"mp3"}), (), ("-c:a", "libmp3lame", "-q:a", "2"),
                      None, audio_only=True),
    "m4a": FormatSpec("M4A (solo audio, AAC)", frozenset(), frozenset({"aac", "alac"}), (), ("-c:a", "aac", "-b:a", "192k"),
                      None, ("-movflags", "+faststart"), audio_only=True),
    "wav": FormatSpec("WAV (solo audio, sin compresión)", frozenset(), frozenset({"pcm_s16le"}), (),
                      ("-c:a", "pcm_s16le"), None, audio_only=True),
}


def _can_copy(allowed: frozenset, codec: str | None) -> bool:
    return "*" in allowed or (codec or "") in allowed


def codec_args(fmt: str, video_codec: str | None, audio_codec: str | None, *, reencode_video: bool = False,
               has_video: bool = True) -> tuple[list[str], bool]:
    """Argumentos de códec para ``fmt`` y si implica recodificar el vídeo."""
    spec = FORMATS[fmt]
    args: list[str] = []
    reenc = False
    if spec.audio_only or not has_video:
        args += ["-vn"]
    elif reencode_video or not _can_copy(spec.video_copy, video_codec):
        args += list(spec.video_encode)
        reenc = True
    else:
        args += ["-c:v", "copy"]
    args += ["-c:a", "copy"] if _can_copy(spec.audio_copy, audio_codec) else list(spec.audio_encode)
    return args, reenc


def convert_media(
    t: FFmpegTools,
    src: Path,
    dest: Path,
    fmt: str,
    duration: float,
    video_codec: str | None,
    audio_codec: str | None,
    has_video: bool,
    cancel: CancelToken | None = None,
    progress: ProgressCb | None = None,
) -> tuple[Path, bool]:
    """Copia o convierte el medio al formato pedido. Devuelve (ruta, se_recodificó_vídeo)."""
    spec = FORMATS[fmt]
    if not spec.audio_only and not has_video:
        raise ExportError(
            tr("La fuente no tiene imagen: no se puede crear un {v}.", v = fmt.upper()),
            hint=tr("Elige un formato de audio (MP3, M4A o WAV)."),
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    cargs, reenc = codec_args(fmt, video_codec, audio_codec, has_video=has_video)
    label = "Convirtiendo" if reenc or spec.audio_only else "Copiando sin recodificar"
    args = [t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", src, "-map", "0:v:0?", "-map", "0:a?",
            "-sn", "-dn", *cargs, *spec.extra, "-progress", "pipe:1", "-nostats", tmp]
    res = run_process(args, on_stdout=_ProgressParser(duration, progress, label), cancel=cancel)
    if not res.ok:
        tmp.unlink(missing_ok=True)
        raise _fail(f"No se ha podido crear el archivo {fmt.upper()}.", res, _encoder_hint(res.stderr_text()))
    replace_with_retry(tmp, dest)
    return dest, reenc


def _encoder_hint(stderr: str) -> str:
    if "Unknown encoder" in stderr or "Encoder not found" in stderr:
        return "Tu FFmpeg no incluye el codificador necesario. Instala una compilación «full» (p. ej. gyan.dev)."
    if "No such filter: 'subtitles'" in stderr:
        return "Tu FFmpeg no incluye libass. Instala una compilación «full» de FFmpeg (p. ej. gyan.dev)."
    return ""


# ---------------------------------------------------------------------------
# Recorte
# ---------------------------------------------------------------------------


def cut_media(
    t: FFmpegTools,
    src: Path,
    dest_dir: Path,
    start: float,
    end: float,
    exact: bool,
    has_video: bool,
    video_codec: str | None,
    audio_codec: str | None,
    cancel: CancelToken | None = None,
    progress: ProgressCb | None = None,
) -> Path:
    """Extrae el tramo [start, end) del medio.

    - Exacto: recodifica (H.264 CRF 18 + AAC, visualmente sin pérdida) y corta en el fotograma exacto.
    - Rápido: copia los flujos sin recodificar; el inicio se ajusta al fotograma clave anterior.
    """
    dur = max(0.05, end - start)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if exact:
        ext = ".mp4" if has_video else ".m4a"
        codec = (["-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p"] if has_video else ["-vn"])
        codec += ["-c:a", "aac", "-b:a", "192k"]
        seek = ["-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}"]
    else:
        ext = src.suffix.lower() or ".mkv"
        codec = ["-c", "copy", "-avoid_negative_ts", "make_zero"]
        seek = ["-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}"]
    dest = dest_dir / f"clip{ext}"
    tmp = dest.with_name("clip.partial" + ext)
    args = [t.ffmpeg, "-hide_banner", "-nostdin", "-y", *seek, "-map", "0:v:0?", "-map", "0:a?", "-sn", "-dn",
            *codec, "-progress", "pipe:1", "-nostats", tmp]
    res = run_process(args, on_stdout=_ProgressParser(dur, progress, "Recortando"), cancel=cancel)
    if not res.ok:
        tmp.unlink(missing_ok=True)
        raise _fail("No se ha podido recortar el vídeo.", res, _encoder_hint(res.stderr_text()))
    for old in dest_dir.glob("clip.*"):
        if old != tmp and old.name != dest.name and ".partial" not in old.name:
            old.unlink(missing_ok=True)
    replace_with_retry(tmp, dest)
    return dest


# ---------------------------------------------------------------------------
# Subtítulos incrustados (burn-in)
# ---------------------------------------------------------------------------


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
    fmt: str = "mp4",
) -> Path:
    """Incrusta los subtítulos en la imagen. Requiere recodificar el vídeo.

    El filtro ``subtitles`` interpreta ``:``, ``\\`` y ``'`` de la ruta, algo muy
    problemático con rutas de Windows (``C:\\...``). Para evitarlo se copia el SRT
    con un nombre ASCII sencillo y FFmpeg se ejecuta con esa carpeta como
    directorio de trabajo, de modo que el filtro solo ve ``burn.srt``.
    """
    spec = FORMATS[fmt if fmt in FORMATS and not FORMATS[fmt].audio_only else "mp4"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = dest.parent / ".burn_tmp"
    work.mkdir(exist_ok=True)
    local_srt = work / "burn.srt"
    shutil.copyfile(srt, local_srt)
    tmp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    vf = f"subtitles=burn.srt:charenc=UTF-8:force_style='{build_force_style(settings)}'"
    if spec.video_encode[1] == "libx264":
        venc = ["-c:v", "libx264", "-preset", settings.burn_preset, "-crf", str(int(settings.burn_crf)), "-pix_fmt", "yuv420p"]
    else:
        venc = list(spec.video_encode)
    aenc = ["-c:a", "copy"] if _can_copy(spec.audio_copy, audio_codec) else list(spec.audio_encode)
    args = [
        t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", video.resolve(),
        "-map", "0:v:0", "-map", "0:a?", "-vf", vf, *venc, *aenc, *spec.extra,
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
        raise _fail("No se ha podido generar el vídeo con subtítulos incrustados.", res, _encoder_hint(res.stderr_text()))
    replace_with_retry(tmp, dest)
    return dest


# ---------------------------------------------------------------------------
# Subtítulos seleccionables (soft subs, sin recodificar vídeo si el formato lo admite)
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
    """Añade pistas de subtítulos seleccionables.

    - MP4/MOV: pistas ``mov_text`` (reproductor de Windows, VLC, QuickTime).
    - MKV: pistas SRT; admite cualquier códec de vídeo y audio.
    - WebM: pistas WebVTT (requiere vídeo VP8/VP9/AV1; si no, se recodifica).
    """
    if not tracks:
        raise ExportError(tr("No hay subtítulos para añadir al vídeo."))
    spec = FORMATS.get(container) or FORMATS["mp4"]
    if spec.audio_only or not spec.subtitle_codec:
        raise ExportError(tr("El formato {v} no admite pistas de subtítulos.", v = container.upper()))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    args: list = [t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", video]
    for track in tracks:
        args += ["-sub_charenc", "UTF-8", "-i", track.path]
    args += ["-map", "0:v?", "-map", "0:a?"]
    for i in range(len(tracks)):
        args += ["-map", f"{i + 1}:0"]
    cargs, _ = codec_args(container, video_codec, audio_codec)
    args += [*cargs, "-c:s", spec.subtitle_codec, *spec.extra]
    for i, track in enumerate(tracks):
        args += [
            f"-metadata:s:s:{i}", f"language={languages.iso639_2(track.language)}",
            f"-metadata:s:s:{i}", f"title={track.title}",
            f"-disposition:s:{i}", "default" if track.default else "0",
        ]
    args += ["-progress", "pipe:1", "-nostats", tmp]
    res = run_process(args, on_stdout=_ProgressParser(duration, progress, "Añadiendo pistas de subtítulos"), cancel=cancel)
    if not res.ok:
        tmp.unlink(missing_ok=True)
        hint = _encoder_hint(res.stderr_text())
        if not hint and "codec not currently supported in container" in res.stderr_text():
            hint = "Este contenedor no admite alguno de los códecs. Elige MKV en las opciones del trabajo."
        raise _fail("No se ha podido crear el vídeo con subtítulos seleccionables.", res, hint)
    replace_with_retry(tmp, dest)
    return dest


def list_streams(t: FFmpegTools, media: Path) -> list[dict]:
    """Utilidad de verificación: devuelve los streams del archivo resultante."""
    res = run_quick([t.ffprobe, "-v", "error", "-print_format", "json", "-show_streams", media], timeout=60)
    if not res.ok:
        return []
    return json.loads("\n".join(res.stdout_tail) or "{}").get("streams", [])
