"""Indexar un episodio: descargar el mp3 → audio 16 kHz → Whisper → fragmentos en la biblioteca.

Cada etapa deja su resultado en ``<espacio>/podcasts/<canal>/``: la transcripción
(``transcripts/<id>.json``) se conserva, así que reindexar no repite Whisper, y el
archivo ``.partial.jsonl`` permite continuar una transcripción interrumpida.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable

from mis.core import download as dl
from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.paths import safe_filename
from mis.engines import fastwhisper
from mis.i18n import tr
from mis.podcasts.library import DOWNLOADING, TRANSCRIBING, EpisodeRow, Library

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
    if tpath.is_file():  # ya transcrito antes (p. ej. se borró de la biblioteca)
        data = json.loads(tpath.read_text(encoding="utf-8"))
        return lib.store_transcript(ep.id, data.get("segments", []), data.get("meta", {}).get("model", model),
                                    data.get("language") or language)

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
    n = lib.store_transcript(ep.id, payload["segments"], model, doc.language or language)
    if not settings.podcast_keep_audio:
        audio.unlink(missing_ok=True)
        lib.set_status(ep.id, "indexed", local_audio="")
    return n


__all__ = ["index_episode", "library_path", "podcasts_dir", "episode_audio_path", "transcript_path",
           "needs_model_download"]
