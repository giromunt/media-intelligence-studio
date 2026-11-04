"""Acceso a transcripciones y traducciones de un trabajo, incluidas correcciones.

Se distinguen siempre tres capas, sin sobrescribir ninguna:
- ``work/transcript.json``: resultado de Whisper o del VTT/SRT importado.
- ``work/translations/<idioma>.json``: resultado del motor de traducción.
- ``*.edited.json``: correcciones manuales del usuario sobre cualquiera de ellas.

Las exportaciones usan la versión corregida cuando existe.
"""

from __future__ import annotations

import time
from pathlib import Path

from mis.jobs.model import Job
from mis.subtitles.model import SubtitleDocument


def transcript_path(job: Job) -> Path:
    return job.work_dir / "transcript.json"


def transcript_edited_path(job: Job) -> Path:
    return job.work_dir / "transcript.edited.json"


def translation_path(job: Job, lang: str) -> Path:
    return job.work_dir / "translations" / f"{lang}.json"


def translation_edited_path(job: Job, lang: str) -> Path:
    return job.work_dir / "translations" / f"{lang}.edited.json"


def effective_transcript_path(job: Job) -> Path | None:
    for p in (transcript_edited_path(job), transcript_path(job)):
        if p.exists():
            return p
    return None


def effective_translation_path(job: Job, lang: str) -> Path | None:
    for p in (translation_edited_path(job, lang), translation_path(job, lang)):
        if p.exists():
            return p
    return None


def load_transcript(job: Job, edited: bool = True) -> SubtitleDocument | None:
    p = effective_transcript_path(job) if edited else (transcript_path(job) if transcript_path(job).exists() else None)
    return SubtitleDocument.load_json(p) if p else None


def load_translation(job: Job, lang: str, edited: bool = True) -> SubtitleDocument | None:
    if edited:
        p = effective_translation_path(job, lang)
    else:
        p = translation_path(job, lang) if translation_path(job, lang).exists() else None
    return SubtitleDocument.load_json(p) if p else None


def available_translations(job: Job) -> list[str]:
    d = job.work_dir / "translations"
    if not d.exists():
        return []
    langs = {p.name.split(".")[0] for p in d.glob("*.json") if ".bak" not in p.name}
    return sorted(langs)


def save_transcript_edits(job: Job, doc: SubtitleDocument) -> Path:
    doc.meta = {**doc.meta, "edited": True, "edited_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    p = transcript_edited_path(job)
    doc.save_json(p)
    return p


def save_translation_edits(job: Job, lang: str, doc: SubtitleDocument) -> Path:
    doc.meta = {**doc.meta, "edited": True, "edited_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    p = translation_edited_path(job, lang)
    doc.save_json(p)
    return p


def has_transcript_edits(job: Job) -> bool:
    return transcript_edited_path(job).exists()


def has_translation_edits(job: Job, lang: str) -> bool:
    return translation_edited_path(job, lang).exists()


def archive_edits(path: Path) -> Path | None:
    """Aparta un archivo de correcciones (no se borra nunca)."""
    if not path.exists():
        return None
    dest = path.with_name(path.name.replace(".json", f".{time.strftime('%Y%m%d-%H%M%S')}.bak.json"))
    path.replace(dest)
    return dest


def discard_transcript_edits(job: Job) -> Path | None:
    return archive_edits(transcript_edited_path(job))


def discard_translation_edits(job: Job, lang: str) -> Path | None:
    return archive_edits(translation_edited_path(job, lang))
