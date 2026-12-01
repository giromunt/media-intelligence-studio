"""Idioma de la interfaz (castellano, catalán o inglés).

El texto original del programa está en castellano y sirve de clave: ``tr("Abrir carpeta")``
devuelve la traducción del idioma elegido o, si no la hay, el mismo texto. Los textos con
datos llevan marcadores con nombre: ``tr("Quedan {n} min", n=3)``.

Las traducciones están en ``mis/locales/<idioma>.json``. El idioma se lee la primera vez que
se necesita (variable ``MIS_LANG`` o ``ui_language`` de los ajustes) y se aplica al arrancar:
cambiarlo en Ajustes pide reiniciar la aplicación. Los procesos auxiliares heredan
``MIS_LANG`` para que sus mensajes salgan en el mismo idioma.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

LANGUAGES = {"es": "Castellano", "ca": "Català", "en": "English"}
DEFAULT = "es"
_LOCALES = Path(__file__).with_name("locales")
_lang: str | None = None
_catalog: dict[str, str] = {}


def settings_language() -> str:
    """Idioma guardado en los ajustes (``es`` si no hay)."""
    try:
        from mis.core import paths

        data = json.loads((paths.data_dir() / "settings.json").read_text(encoding="utf-8"))
        return str(data.get("ui_language") or DEFAULT)
    except Exception:  # noqa: BLE001 - sin ajustes todavía: castellano
        return DEFAULT


def set_language(lang: str | None) -> str:
    """Fija el idioma (``None`` = el de la variable de entorno o los ajustes) y carga su catálogo."""
    global _lang, _catalog
    lang = (lang or os.environ.get("MIS_LANG") or settings_language()).strip().lower()
    if lang not in LANGUAGES:
        lang = DEFAULT
    _lang = lang
    _catalog = {}
    if lang != DEFAULT:
        try:
            _catalog = json.loads((_LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("No se encuentran las traducciones de la interfaz (%s)", lang)
    os.environ["MIS_LANG"] = lang  # procesos auxiliares
    return lang


def language() -> str:
    return _lang if _lang is not None else set_language(None)


def tr(text: str, /, **values) -> str:
    """Texto de la interfaz en el idioma elegido (con ``values`` rellena los marcadores)."""
    if _lang is None:
        set_language(None)
    out = _catalog.get(text, text) or text
    if values:
        try:
            return out.format(**values)
        except (KeyError, IndexError, ValueError):  # traducción con un marcador mal escrito
            return text.format(**values)
    return out


__all__ = ["LANGUAGES", "DEFAULT", "tr", "set_language", "language", "settings_language"]
