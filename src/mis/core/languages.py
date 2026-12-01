"""Idiomas soportados por la interfaz y metadatos para contenedores."""

from __future__ import annotations

from mis.i18n import tr

from dataclasses import dataclass


@dataclass(frozen=True)
class Language:
    code: str  # ISO 639-1 (lo que usa Whisper)
    name: str  # nombre en castellano
    native: str  # nombre en su propio idioma (para prompts)
    iso639_2: str  # código de 3 letras para metadatos MP4/MKV


LANGUAGES: list[Language] = [
    Language("es", tr("Castellano"), "español", "spa"),
    Language("ca", tr("Catalán"), "català", "cat"),
    Language("en", tr("Inglés"), "English", "eng"),
    Language("fr", tr("Francés"), "français", "fra"),
    Language("de", tr("Alemán"), "Deutsch", "deu"),
    Language("it", tr("Italiano"), "italiano", "ita"),
    Language("pt", tr("Portugués"), "português", "por"),
    Language("eu", tr("Euskera"), "euskara", "eus"),
    Language("gl", tr("Gallego"), "galego", "glg"),
    Language("nl", tr("Neerlandés"), "Nederlands", "nld"),
    Language("zh", tr("Chino"), "中文", "zho"),
    Language("ja", tr("Japonés"), "日本語", "jpn"),
    Language("ru", tr("Ruso"), "русский", "rus"),
    Language("ar", tr("Árabe"), "العربية", "ara"),
]

BY_CODE = {lang.code: lang for lang in LANGUAGES}

# Idiomas destino que se ofrecen de forma destacada (spec 4.3).
PRIMARY_TARGETS = ["es", "ca", "en"]


def name(code: str | None) -> str:
    if not code:
        return "Desconocido"
    lang = BY_CODE.get(code)
    return lang.name if lang else code


def iso639_2(code: str | None) -> str:
    if not code:
        return "und"
    lang = BY_CODE.get(code)
    return lang.iso639_2 if lang else "und"


def english_name(code: str) -> str:
    """Nombre en inglés para instrucciones de los modelos de lenguaje."""
    return {
        "es": "Spanish (Spain)",
        "ca": "Catalan",
        "en": "English",
        "fr": "French",
        "de": "German",
        "it": "Italian",
        "pt": "Portuguese",
        "eu": "Basque",
        "gl": "Galician",
        "nl": "Dutch",
        "zh": "Chinese (Simplified)",
        "ja": "Japanese",
        "ru": "Russian",
        "ar": "Arabic",
    }.get(code, code)
