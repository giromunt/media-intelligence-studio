"""Indexar un episodio: descargar el mp3 → audio 16 kHz → Whisper → fragmentos en la biblioteca.

Cada etapa deja su resultado en ``<espacio>/podcasts/<canal>/``: la transcripción
(``transcripts/<id>.json``) se conserva, así que reindexar no repite Whisper, y el
archivo ``.partial.jsonl`` permite continuar una transcripción interrumpida.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
from pathlib import Path
from typing import Callable

from mis.core import download as dl
from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.paths import safe_filename
from mis.engines import fastwhisper
from mis.i18n import tr
from mis.podcasts.library import DOWNLOADING, TRANSCRIBING, EpisodeRow, Library, Podcast, chunk_segments

log = logging.getLogger(__name__)

Progress = Callable[[float | None, str], None]


def podcasts_dir(settings: Settings) -> Path:
    return settings.resolved_workspace() / "podcasts"


def library_path(settings: Settings) -> Path:
    return podcasts_dir(settings) / "biblioteca.sqlite"


def episode_dir(settings: Settings, ep: EpisodeRow) -> Path:
    return podcasts_dir(settings) / f"canal-{ep.podcast_id}"


def audio_suffix(url: str) -> str:
    tail = url.split("?", 1)[0].rsplit("/", 1)[-1].lower()
    for ext in (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav"):
        if tail.endswith(ext):
            return ext
    return ".mp3"


def episode_audio_path(settings: Settings, ep: EpisodeRow) -> Path:
    name = safe_filename(ep.title, max_len=70, fallback="episodio")
    return episode_dir(settings, ep) / "audio" / f"{ep.id} {name}{audio_suffix(ep.audio_url)}"


def transcript_path(settings: Settings, ep: EpisodeRow) -> Path:
    return episode_dir(settings, ep) / "transcripts" / f"{ep.id}.json"


# --- Transcripciones en TXT, en una carpeta fácil de encontrar --------------------
_BAD = re.compile(r'[<>"/\\|?*\x00-\x1f]')


def readable_name(text: str, max_len: int = 110, fallback: str = "episodio") -> str:
    """Nombre de archivo legible: «:» pasa a « -», sin guiones bajos ni caracteres no válidos."""
    text = (text or "").replace(":", " -")
    text = _BAD.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .-")
    return safe_filename(text, max_len=max_len, fallback=fallback)


def short_title(ep_title: str, podcast_title: str) -> str:
    """Quita el nombre del podcast al principio del título («Los Aristócratas - 113 - …» → «113 - …»)."""
    if podcast_title:
        pat = r"^\s*" + re.escape(podcast_title) + r"\s*[-–—:·|]?\s*"
        rest = re.sub(pat, "", ep_title, count=1, flags=re.I)
        if rest.strip():
            return rest.strip()
    return ep_title


def documents_dir() -> Path:
    if os.name == "nt":
        try:  # carpeta Documentos real (puede estar en OneDrive o en otra unidad)
            import ctypes
            from ctypes import wintypes

            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except Exception:  # noqa: BLE001
            pass
    docs = Path.home() / "Documents"
    return docs if docs.is_dir() else Path.home()


def export_root(settings: Settings) -> Path:
    if settings.podcast_export_dir:
        return Path(settings.podcast_export_dir)
    return documents_dir() / "Media Intelligence Studio" / "Podcasts"


def txt_path(settings: Settings, podcast_title: str, ep: EpisodeRow) -> Path:
    folder = export_root(settings) / readable_name(podcast_title, 80, "Podcast") / "Transcripciones"
    return folder / f"{readable_name(short_title(ep.title, podcast_title))}.txt"


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def export_txt(settings: Settings, pod: Podcast | None, ep: EpisodeRow, segments: list[dict],
               model: str = "", language: str = "") -> Path:
    """Escribe la transcripción completa en párrafos de ~30 s con su minuto. Devuelve la ruta."""
    ptitle = pod.title if pod else ep.podcast_title
    path = txt_path(settings, ptitle, ep)
    path.parent.mkdir(parents=True, exist_ok=True)
    end = max((float(s.get("end", 0)) for s in segments), default=0.0)
    info = [tr("Publicado: {v}", v=dt.datetime.fromtimestamp(ep.published).strftime("%d/%m/%Y"))] if ep.published else []
    info.append(tr("Duración transcrita: {v}", v=_clock(end)))
    lines = [ptitle, short_title(ep.title, ptitle), " · ".join(info)]
    if ep.link:
        lines.append(ep.link)
    lines.append(tr("Transcripción automática con Whisper ({model}, {lang}). Puede contener errores.",
                    model=model or "?", lang=language or "?"))
    lines.append("")
    for start, _end, text in chunk_segments(segments):
        lines.append(f"[{_clock(start)}] {text}")
        lines.append("")
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8-sig", newline="\r\n")  # CRLF también en Windows
    os.replace(tmp, path)
    return path


def export_existing(lib: Library, settings: Settings, only_missing: bool = True) -> int:
    """Crea los TXT de los episodios ya indexados que aún no lo tienen (a partir del JSON guardado)."""
    pods = {p.id: p for p in lib.podcasts()}
    done = 0
    for ep in lib.episodes():
        if ep.status != "indexed":
            continue
        pod = pods.get(ep.podcast_id)
        if only_missing and txt_path(settings, pod.title if pod else ep.podcast_title, ep).is_file():
            continue
        tpath = transcript_path(settings, ep)
        if not tpath.is_file():
            continue
        try:
            data = json.loads(tpath.read_text(encoding="utf-8"))
            export_txt(settings, pod, ep, data.get("segments", []), data.get("meta", {}).get("model", ""),
                       data.get("language", ""))
            done += 1
        except (OSError, ValueError) as exc:
            log.warning("No se ha podido crear el TXT del episodio %s: %s", ep.id, exc)
    return done


def needs_model_download(settings: Settings) -> bool:
    """El modelo rápido elegido para podcasts todavía no está en este ordenador."""
    model = settings.podcast_model or "small"
    return (settings.whisper_backend or "auto") != "openai-whisper" and fastwhisper.package_available() \
        and not fastwhisper.model_ready(settings, model)


def index_episode(lib: Library, settings: Settings, ep: EpisodeRow, language: str = "",
                  cancel: CancelToken | None = None, progress: Progress | None = None,
                  factory=None, vocabulary: str = "") -> int:
    """Indexa ``ep`` y devuelve cuántos fragmentos se han guardado."""
    from mis.engines import ffmpeg as ff
    from mis.engines.transcriber import TranscriptionRequest, Transcriber

    model = settings.podcast_model or "small"
    tpath = transcript_path(settings, ep)
    pod = lib.podcast(ep.podcast_id)
    if tpath.is_file():  # ya transcrito antes (p. ej. se borró de la biblioteca)
        data = json.loads(tpath.read_text(encoding="utf-8"))
        segs, mdl, lang = data.get("segments", []), data.get("meta", {}).get("model", model), data.get("language") or language
        export_txt(settings, pod, ep, segs, mdl, lang)
        return lib.store_transcript(ep.id, segs, mdl, lang)

    audio = Path(ep.local_audio) if ep.local_audio and Path(ep.local_audio).is_file() else episode_audio_path(settings, ep)
    if not audio.is_file():
        lib.set_status(ep.id, DOWNLOADING)
        dl.download(ep.audio_url, audio, cancel=cancel, progress=progress, label=ep.title[:60], timeout=120)
    lib.set_status(ep.id, DOWNLOADING, local_audio=str(audio))

    tools = factory.ffmpeg() if factory else ff.FFmpegTools.from_settings(settings)
    duration = ep.duration
    try:
        duration = float(ff.probe(tools, audio).get("duration") or 0) or duration
    except Exception:  # noqa: BLE001 - la duración del feed basta para el progreso
        log.info("ffprobe no ha podido leer %s", audio)
    wav = tpath.with_name(f"{ep.id}.wav")
    lib.set_status(ep.id, TRANSCRIBING, local_audio=str(audio))
    if progress:
        progress(None, tr("Preparando el audio"))
    ff.extract_audio(tools, audio, wav, duration, cancel=cancel, progress=progress)
    try:
        if needs_model_download(settings):
            if progress:
                progress(None, tr("Descargando el modelo «{model}» de Whisper", model=model))
            fastwhisper.download(settings, model, cancel=cancel)
        transcriber = factory.transcriber() if factory else Transcriber(settings)
        req = TranscriptionRequest(audio=wav, output=tpath.with_suffix(".tmp.json"), model=model,
                                   language=language or None, duration=duration,
                                   partial=tpath.with_suffix(".partial.jsonl"),
                                   vocabulary=vocabulary[:400])
        doc = transcriber.transcribe(req, cancel=cancel, progress=progress)
    finally:
        wav.unlink(missing_ok=True)
    payload = {"language": doc.language, "meta": {**doc.meta, "model": model},
               "segments": [s.to_dict() for s in doc.segments]}
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    req.output.unlink(missing_ok=True)
    req.partial.unlink(missing_ok=True)
    export_txt(settings, pod, ep, payload["segments"], model, doc.language or language)
    n = lib.store_transcript(ep.id, payload["segments"], model, doc.language or language)
    if not settings.podcast_keep_audio:
        audio.unlink(missing_ok=True)
        lib.set_status(ep.id, "indexed", local_audio="")
    return n


__all__ = ["index_episode", "export_txt", "export_existing", "txt_path", "export_root", "short_title", "library_path", "podcasts_dir", "episode_audio_path", "transcript_path",
           "needs_model_download"]
