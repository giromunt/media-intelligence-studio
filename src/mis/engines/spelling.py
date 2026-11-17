"""Revisión ortográfica de traducciones con diccionarios Hunspell.

Los modelos pequeños (p. ej. gemma3:4b) a veces generan palabras inexistentes
(«amenándolo» en lugar de «amenazándolo»). Con un diccionario Hunspell se
detectan de forma fiable y barata (~0,1 ms por palabra), lo que permite:

1. Marcar el segmento para revisión («ortografía») con sugerencias.
2. Pedir al modelo una corrección dirigida solo para esos segmentos.

Los diccionarios proceden del repositorio oficial de LibreOffice y se descargan
una única vez a ``data/dictionaries`` (operación externa explícita, la realiza
Instalar.bat o el botón de Diagnóstico). Sin diccionario, la revisión se omite.
"""

from __future__ import annotations

import shutil
import sys

import logging
import re
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from mis.core import paths

log = logging.getLogger(__name__)

BASE_URL = "https://raw.githubusercontent.com/LibreOffice/dictionaries/master/"

# idioma -> (ruta en el repositorio de LibreOffice sin extensión, nombre local)
SOURCES: dict[str, tuple[str, str]] = {
    "es": ("es/es_ES", "es_ES"),
    "ca": ("ca/dictionaries/ca", "ca"),
    "en": ("en/en_US", "en_US"),
    "de": ("de/de_DE_frami", "de_DE"),
    "it": ("it_IT/it_IT", "it_IT"),
    "pt": ("pt_PT/pt_PT", "pt_PT"),
}

_WORD = re.compile(r"[^\W\d_]+(?:['’\-·][^\W\d_]+)*", re.UNICODE)

_cache: dict[str, object] = {}
_lock = threading.Lock()


def dictionaries_dir() -> Path:
    p = paths.data_dir() / "dictionaries"
    p.mkdir(parents=True, exist_ok=True)
    if getattr(sys, "frozen", False) and not any(p.glob("*.dic")):
        # La versión instalada trae los diccionarios dentro; se copian una vez a los datos del usuario.
        bundled = Path(getattr(sys, "_MEIPASS", "")) / "dictionaries"
        for f in bundled.glob("*.*") if bundled.is_dir() else []:
            try:
                shutil.copy2(f, p / f.name)
            except OSError:
                pass
    return p


def dictionary_files(lang: str, directory: Path | None = None) -> tuple[Path, Path] | None:
    src = SOURCES.get(lang)
    if not src:
        return None
    base = (directory or dictionaries_dir()) / src[1]
    dic, aff = base.with_suffix(".dic"), base.with_suffix(".aff")
    return (dic, aff) if dic.is_file() and aff.is_file() else None


def installed_languages(directory: Path | None = None) -> list[str]:
    return [lang for lang in SOURCES if dictionary_files(lang, directory)]


def download(langs: list[str] | None = None, directory: Path | None = None, timeout: float = 60) -> list[str]:
    """Descarga los diccionarios que falten. Devuelve los idiomas descargados."""
    directory = directory or dictionaries_dir()
    directory.mkdir(parents=True, exist_ok=True)
    done = []
    from mis.core import net

    opener = urllib.request.build_opener(net.https_handler())
    for lang in langs or list(SOURCES):
        if lang not in SOURCES or dictionary_files(lang, directory):
            continue
        remote, local = SOURCES[lang]
        try:
            for ext in (".aff", ".dic"):
                with opener.open(BASE_URL + remote + ext, timeout=timeout) as resp:
                    data = resp.read()
                tmp = directory / f"{local}{ext}.part"
                tmp.write_bytes(data)
                tmp.replace(directory / f"{local}{ext}")
            done.append(lang)
        except OSError as exc:
            log.warning("No se pudo descargar el diccionario %s: %s", lang, exc)
    return done


def _load(lang: str, directory: Path | None = None):
    key = f"{lang}:{directory or ''}"
    with _lock:
        if key in _cache:
            return _cache[key]
        files = dictionary_files(lang, directory)
        d = None
        if files:
            try:
                from spylls.hunspell import Dictionary  # type: ignore

                d = Dictionary.from_files(str(files[0].with_suffix("")))
            except Exception:
                log.exception("Diccionario %s ilegible", lang)
        _cache[key] = d
        return d


def available(lang: str, directory: Path | None = None) -> bool:
    return _load(lang, directory) is not None


def clear_cache() -> None:
    with _lock:
        _cache.clear()


@dataclass
class SpellIssue:
    word: str
    suggestions: list[str]


def _known(d, word: str) -> bool:
    try:
        if d.lookup(word) or d.lookup(word.lower()):
            return True
        # Elisiones y pronombres enclíticos con guion/apóstrofo (catalán, inglés).
        for part in re.split(r"['’\-]", word):
            if part and not (d.lookup(part) or d.lookup(part.lower())):
                return False
        return "'" in word or "’" in word or "-" in word
    except Exception:  # entrada rara: nunca bloquear la traducción
        return True


def check(
    text: str,
    lang: str,
    source_text: str = "",
    protected: list[str] | None = None,
    suggest: bool = True,
    directory: Path | None = None,
) -> list[SpellIssue] | None:
    """Palabras que no existen en el idioma. ``None`` si no hay diccionario.

    No se señalan: palabras presentes en el texto de origen (nombres propios,
    marcas), siglas en mayúsculas, términos del glosario ni palabras de una letra.
    """
    d = _load(lang, directory)
    if d is None:
        return None
    src_words = {w.lower() for w in _WORD.findall(source_text or "")}
    prot = {w.lower() for term in (protected or []) for w in _WORD.findall(term)}
    issues: list[SpellIssue] = []
    seen: set[str] = set()
    for w in _WORD.findall(text or ""):
        lw = w.lower()
        if len(w) < 2 or lw in seen or lw in src_words or lw in prot or (w.isupper() and len(w) <= 6):
            continue
        seen.add(lw)
        if _known(d, w):
            continue
        sugg: list[str] = []
        if suggest:
            try:
                for s in d.suggest(w):
                    sugg.append(s)
                    if len(sugg) >= 3:
                        break
            except Exception:
                pass
        issues.append(SpellIssue(w, sugg))
    return issues
