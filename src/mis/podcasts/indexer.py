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
from mis.core.cancel import CancelledError
from mis.core.errors import MISError
from mis.podcasts import feeds
from mis.podcasts import summary as summary_mod
from mis.podcasts.library import (DOWNLOADING, INDEXED, SUMMARIZING, TRANSCRIBING, EpisodeRow, Library, Podcast,
                                  chunk_segments)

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


def keeps_audio(settings: Settings, ep: EpisodeRow) -> bool:
    return bool(settings.podcast_keep_audio or ep.keep_audio)


def audio_root(settings: Settings, podcast_title: str) -> Path:
    """Carpeta de los mp3 de un podcast.

    Por defecto, «Audio» junto a las transcripciones. Con ``podcast_audio_dir`` (por ejemplo
    una carpeta compartida del NAS) queda ``<carpeta>\\<podcast>``.
    """
    name = readable_name(podcast_title, 80, "Podcast")
    if (settings.podcast_audio_dir or "").strip():
        return Path(settings.podcast_audio_dir.strip()) / name
    return export_root(settings) / name / "Audio"


def kept_audio_path(settings: Settings, podcast_title: str, ep: EpisodeRow) -> Path:
    """mp3 que se conserva: en la carpeta de audio del podcast, con el título del episodio."""
    return audio_root(settings, podcast_title) / f"{readable_name(short_title(ep.title, podcast_title))}{audio_suffix(ep.audio_url)}"


def has_local_audio(ep: EpisodeRow) -> bool:
    return bool(ep.local_audio) and Path(ep.local_audio).is_file()


def episode_audio_path(settings: Settings, ep: EpisodeRow) -> Path:
    if keeps_audio(settings, ep):
        return kept_audio_path(settings, ep.podcast_title, ep)
    name = safe_filename(ep.title, max_len=70, fallback="episodio")
    return episode_dir(settings, ep) / "audio" / f"{ep.id} {name}{audio_suffix(ep.audio_url)}"


def fetch_audio(ep: EpisodeRow, dest: Path, probe: Callable[[Path], float], cancel=None, progress=None) -> float:
    """Descarga el audio entero en ``dest`` y devuelve su duración.

    El enlace del RSS de iVoox pasa por un servidor de anuncios que, en algunos episodios,
    entrega solo los primeros ~12 min. El de escucha de la web da el mp3 entero: se prueba
    primero y, si falla o sale corto, el siguiente. Nunca se deja un mp3 cortado.
    """
    duration = 0.0
    dest.parent.mkdir(parents=True, exist_ok=True)
    for url in audio_urls(ep):
        try:
            dl.download(url, dest, cancel=cancel, progress=progress, label=ep.title[:60], timeout=120,
                        headers={"User-Agent": feeds.USER_AGENT})
        except MISError as exc:
            log.warning("Episodio %s: %s falla (%s)", ep.id, url, exc.message)
            continue
        duration = probe(dest)
        if not is_short(duration, ep.duration):
            return duration
        log.warning("Episodio %s: %s da %.0f s de %.0f s", ep.id, url, duration, ep.duration)
        dest.unlink(missing_ok=True)
    raise MISError(tr("El audio descargado está incompleto ({v} de {v2}).", v=_clock(duration),
                      v2=_clock(ep.duration)) if duration else
                   tr("No se ha podido descargar el audio del episodio."),
                   hint=tr("iVoox ha cortado la descarga. Vuelve a intentarlo más tarde."))


def download_audio(lib: Library, settings: Settings, ep: EpisodeRow, cancel=None, progress=None,
                   probe: Callable[[Path], float] | None = None) -> Path:
    """Solo descargar: deja el mp3 entero en la carpeta de audio del podcast, sin transcribir.

    Si ya estaba descargado (en otra carpeta, por ejemplo antes de cambiar la de audio), se
    mueve en lugar de volver a bajarlo. El estado del episodio no cambia: se puede indexar
    después y aprovechará este mp3.
    """
    probe = probe or (lambda p: _audio_seconds(settings, p))
    dest = kept_audio_path(settings, ep.podcast_title, ep)
    if has_local_audio(ep) and Path(ep.local_audio) != dest:
        import shutil

        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(ep.local_audio, dest)
    if dest.is_file() and is_short(probe(dest), ep.duration):
        log.warning("mp3 cortado del episodio %s: se vuelve a descargar", ep.id)
        dest.unlink(missing_ok=True)
    if not dest.is_file():
        fetch_audio(ep, dest, probe, cancel=cancel, progress=progress)
    lib.set_status(ep.id, ep.status, ep.error, local_audio=str(dest))
    lib.set_keep_audio(ep.id, True)
    lib.set_size(ep.id, dest.stat().st_size)
    return dest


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
               model: str = "", language: str = "", summary: dict | None = None, laughs: dict | None = None) -> Path:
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
    lines += summary_lines(summary, laughs, segments)
    for start, _end, text in chunk_segments(segments):
        lines.append(f"[{_clock(start)}] {text}")
        lines.append("")
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8-sig", newline="\r\n")  # CRLF también en Windows
    os.replace(tmp, path)
    return path


def text_at(segments: list[dict], t0: float, t1: float, limit: int = 220) -> str:
    text = " ".join(str(s.get("text", "")).strip() for s in segments
                    if float(s.get("end", 0)) >= t0 - 2 and float(s.get("start", 0)) <= t1 + 2)
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def summary_lines(summary: dict | None, laughs: dict | None, segments: list[dict]) -> list[str]:
    out: list[str] = []
    if summary:
        people = ", ".join(p["name"] + (f" ({p['role']})" if p.get("role") else "") for p in summary.get("participants", []))
        if people:
            out += [tr("Participantes: {v}", v=people)]
        if summary.get("mentioned"):
            out.append(tr("Se habla de: {v}", v=", ".join(summary["mentioned"])))
        if people or summary.get("mentioned"):
            out.append("")
        if summary.get("short"):
            out += [tr("RESUMEN"), summary["short"], ""]
        if summary.get("long"):
            out += [tr("RESUMEN EXTENSO"), summary["long"], ""]
        if summary.get("topics"):
            out.append(tr("TEMAS"))
            out += [f"[{_clock(t['start'])}] {t['title']}" for t in summary["topics"]]
            out.append("")
        out.append(tr("(Resumen automático con {model} a partir de la transcripción.)", model=summary.get("model") or "IA local"))
        out.append("")
    if laughs and laughs.get("moments"):
        out.append(tr("MOMENTOS CON MÁS RISAS"))
        best = sorted(laughs["moments"], key=lambda m: -m["score"])
        for m in best:
            out.append(f"[{_clock(m['start'])}] {text_at(segments, m['start'], m['end'])}")
        out.append("")
    if out:
        out += [tr("TRANSCRIPCIÓN"), ""]
    return out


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
                       data.get("language", ""), summary=lib.summary(ep.id), laughs=lib.laughs(ep.id))
            done += 1
        except (OSError, ValueError) as exc:
            log.warning("No se ha podido crear el TXT del episodio %s: %s", ep.id, exc)
    return done


def needs_model_download(settings: Settings) -> bool:
    """El modelo rápido elegido para podcasts todavía no está en este ordenador."""
    model = settings.podcast_model or "small"
    return (settings.whisper_backend or "auto") != "openai-whisper" and fastwhisper.package_available() \
        and not fastwhisper.model_ready(settings, model)


def audio_urls(ep: EpisodeRow) -> list[str]:
    """Direcciones del mp3 por orden de preferencia (iVoox: la de escucha de la web primero)."""
    urls = []
    iid = feeds.ivoox_episode_id(feeds.Episode(ep.guid, "", 0, 0, ep.audio_url, ep.link))
    if iid and "ivoox." in (ep.audio_url + ep.link + ep.guid).lower():
        urls.append(f"https://www.ivoox.com/listen_mn_{iid}_1.mp3")
    if ep.audio_url and ep.audio_url not in urls:
        urls.append(ep.audio_url)
    return urls


def is_short(have: float, expected: float, ratio: float = 0.9) -> bool:
    """El audio (o la transcripción) dura bastante menos de lo que dice el RSS."""
    return bool(have and expected and expected > 120 and have < ratio * expected)


def forget_transcript(lib: Library, settings: Settings, ep: EpisodeRow) -> None:
    """Para volver a transcribir: borra la transcripción guardada (y lo que depende de ella)."""
    tpath = transcript_path(settings, ep)
    for p in (tpath, tpath.with_suffix(".partial.jsonl"), tpath.with_suffix(".tmp.json")):
        p.unlink(missing_ok=True)
    if ep.local_audio and not keeps_audio(settings, ep):
        Path(ep.local_audio).unlink(missing_ok=True)  # podía ser el mp3 cortado
    elif ep.local_audio and is_short(_audio_seconds(settings, Path(ep.local_audio)), ep.duration):
        Path(ep.local_audio).unlink(missing_ok=True)
    lib.reset_episode(ep.id)


def _audio_seconds(settings: Settings, path: Path) -> float:
    try:
        from mis.engines import ffmpeg as ff

        return float(ff.probe(ff.FFmpegTools.from_settings(settings), path).get("duration") or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def needs_laughs(settings: Settings, ep: EpisodeRow) -> bool:
    from mis.engines import laughs

    return bool(settings.podcast_laughs) and not ep.has_laughs and laughs.available()


def needs_summary(settings: Settings, ep: EpisodeRow) -> bool:
    return bool(settings.podcast_summaries) and not ep.has_summary


def pending_steps(settings: Settings, ep: EpisodeRow) -> list[str]:
    """Lo que falta de un episodio: ``transcript``, ``laughs`` y/o ``summary``."""
    steps = []
    if ep.status != INDEXED or not transcript_path(settings, ep).is_file():
        steps.append("transcript")
    if needs_laughs(settings, ep):
        steps.append("laughs")
    if needs_summary(settings, ep):
        steps.append("summary")
    return steps


def index_episode(lib: Library, settings: Settings, ep: EpisodeRow, language: str = "",
                  cancel: CancelToken | None = None, progress: Progress | None = None,
                  factory=None, vocabulary: str = "") -> int:
    """Completa lo que falte del episodio (transcripción, risas, resumen). Devuelve los fragmentos indexados.

    Orden: descargar → WAV 16 kHz → Whisper → risas (mismo WAV) → borrar el audio →
    indexar → resumen con Ollama. Un fallo del resumen no estropea el indexado.
    """
    from mis.engines import ffmpeg as ff
    from mis.engines import laughs as laugh_engine
    from mis.engines.transcriber import TranscriptionRequest, Transcriber

    model = settings.podcast_model or "small"
    tpath = transcript_path(settings, ep)
    pod = lib.podcast(ep.podcast_id)
    want_laughs = needs_laughs(settings, ep)
    payload = json.loads(tpath.read_text(encoding="utf-8")) if tpath.is_file() else None

    if payload is None or want_laughs:
        audio = Path(ep.local_audio) if ep.local_audio and Path(ep.local_audio).is_file() else episode_audio_path(settings, ep)
        tools = factory.ffmpeg() if factory else ff.FFmpegTools.from_settings(settings)

        def probed() -> float:
            try:
                return float(ff.probe(tools, audio).get("duration") or 0)
            except Exception:  # noqa: BLE001 - la duración del feed basta para el progreso
                log.info("ffprobe no ha podido leer %s", audio)
                return 0.0

        duration = probed() if audio.is_file() else 0.0
        if not audio.is_file() or is_short(duration, ep.duration):
            if audio.is_file():  # mp3 a medias de otro intento
                log.warning("Audio incompleto del episodio %s: %.0f s de %.0f s.", ep.id, duration, ep.duration)
                audio.unlink(missing_ok=True)
            lib.set_status(ep.id, DOWNLOADING)
            duration = fetch_audio(ep, audio, lambda _p: probed(), cancel=cancel, progress=progress)
        lib.set_status(ep.id, DOWNLOADING, local_audio=str(audio))
        duration = duration or ep.duration
        tpath.parent.mkdir(parents=True, exist_ok=True)
        wav = tpath.with_name(f"{ep.id}.wav")
        lib.set_status(ep.id, TRANSCRIBING, local_audio=str(audio))
        if progress:
            progress(None, tr("Preparando el audio"))
        ff.extract_audio(tools, audio, wav, duration, cancel=cancel, progress=progress)
        try:
            if payload is None:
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
                payload = {"language": doc.language, "meta": {**doc.meta, "model": model},
                           "segments": [seg.to_dict() for seg in doc.segments]}
                tpath.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                req.output.unlink(missing_ok=True)
                req.partial.unlink(missing_ok=True)
            if want_laughs:
                try:
                    detector = factory.laughs if factory and hasattr(factory, "laughs") else laugh_engine.detect
                    raw = detector(wav, tpath.with_name(f"{ep.id}.risas.json"), cancel=cancel, progress=progress)
                    lib.set_laughs(ep.id, laugh_engine.analyze(raw))
                    tpath.with_name(f"{ep.id}.risas.json").unlink(missing_ok=True)
                except CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - sin risas el episodio sigue siendo útil
                    log.warning("Risas del episodio %s: %s", ep.id, exc)
        finally:
            wav.unlink(missing_ok=True)
        if audio.is_file():
            lib.set_size(ep.id, audio.stat().st_size)  # tamaño real
        if not keeps_audio(settings, ep):
            audio.unlink(missing_ok=True)
            lib.set_status(ep.id, TRANSCRIBING, local_audio="")

    segs = payload.get("segments", [])
    mdl = payload.get("meta", {}).get("model", model)
    lang = payload.get("language") or language
    n = lib.store_transcript(ep.id, segs, mdl, lang)  # ya se puede buscar
    ep = lib.episode(ep.id) or ep
    if needs_summary(settings, ep) and segs:
        lib.set_status(ep.id, SUMMARIZING)
        try:
            llm = factory.llm() if factory and hasattr(factory, "llm") else summary_mod.local_llm(settings)
            data = summary_mod.summarize(llm, pod.title if pod else ep.podcast_title, ep.title, ep.description,
                                         segs, lang or (pod.language if pod else "") or "es", cancel=cancel,
                                         progress=progress, author=pod.author if pod else "")
            lib.set_summary(ep.id, data, summary_mod.summary_text(data))
        except CancelledError:
            raise
        except MISError as exc:
            lib.set_summary_error(ep.id, exc.message + (" " + exc.hint if exc.hint else ""))
            log.warning("Resumen del episodio %s: %s %s", ep.id, exc.message, exc.detail[-500:])
        except Exception as exc:  # noqa: BLE001
            lib.set_summary_error(ep.id, tr("Error inesperado: {v}", v=type(exc).__name__))
            log.warning("Resumen del episodio %s", ep.id, exc_info=True)
        finally:
            lib.set_status(ep.id, INDEXED)
        ep = lib.episode(ep.id) or ep
    export_txt(settings, pod, ep, segs, mdl, lang, summary=lib.summary(ep.id), laughs=lib.laughs(ep.id))
    return n


__all__ = ["audio_root", "fetch_audio", "has_local_audio", "forget_transcript", "is_short", "download_audio", "kept_audio_path", "keeps_audio", "index_episode", "export_txt", "export_existing", "txt_path", "export_root", "short_title", "library_path", "podcasts_dir", "episode_audio_path", "transcript_path",
           "needs_model_download", "pending_steps", "needs_laughs", "needs_summary"]
