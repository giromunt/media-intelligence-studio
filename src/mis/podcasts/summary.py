"""Resumen de un episodio con el modelo local de Ollama (nada sale del ordenador).

Un episodio de 2–3 h no cabe de una vez en un modelo local, así que se hace en dos
pasos: notas de cada bloque de ~10 min (con su minuto) y, con esas notas más el título
y la descripción del RSS, el resultado final: quién participa, un resumen breve, uno
extenso y los temas con el minuto en que empiezan. Solo se usa lo que se dice en el
episodio y lo que pone el RSS.
"""

from __future__ import annotations

import logging
import re
from typing import Callable

from mis.core import pause
from mis.core.cancel import CancelledError, CancelToken
from mis.core.config import Settings
from mis.i18n import tr

log = logging.getLogger(__name__)

SUMMARY_VERSION = 3  # 3: invitados del título, participantes comprobados en la transcripción, un tema por bloque
BLOCK_SECONDS = 600.0
MAX_BLOCK_CHARS = 14000
LANG_NAMES = {"es": "castellano", "ca": "catalán", "en": "inglés", "fr": "francés", "it": "italiano",
              "pt": "portugués", "de": "alemán", "gl": "gallego", "eu": "euskera"}

BLOCK_SCHEMA = {
    "type": "object",
    "properties": {
        "resumen": {"type": "string"},
        "temas": {"type": "array", "items": {"type": "string"}},
        "nombres": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["resumen", "temas", "nombres"],
}
FINAL_SCHEMA = {
    "type": "object",
    "properties": {
        "participantes": {"type": "array", "items": {
            "type": "object",
            "properties": {"nombre": {"type": "string"}, "papel": {"type": "string"}},
            "required": ["nombre", "papel"]}},
        "mencionados": {"type": "array", "items": {"type": "string"}},
        "resumen_breve": {"type": "string"},
        "resumen_extenso": {"type": "string"},
    },
    "required": ["participantes", "mencionados", "resumen_breve", "resumen_extenso"],
}

BLOCK_SYSTEM = (
    "Eres documentalista de una emisora. Recibes la transcripción automática de un fragmento de un podcast "
    "(puede tener errores, sobre todo en nombres propios). Escribe en {lang}. Usa solo lo que se dice en el "
    "fragmento, sin inventar ni valorar. Devuelve JSON con: «resumen» (2 o 3 frases concretas: qué cuentan, "
    "de qué película, programa, persona o anécdota hablan), «temas» (de 1 a 3 temas concretos, por ejemplo "
    "«El yogur helado» y no «Gastronomía») y «nombres» (como mucho 5 personas de las que más se habla)."
)
FINAL_SYSTEM = (
    "Eres documentalista de una emisora. Recibes el título y la descripción oficial de un episodio de podcast, "
    "el autor del canal y notas de cada bloque de unos 10 minutos con el minuto en que empieza. Escribe en "
    "{lang}. Usa solo esa información, sin inventar. Devuelve JSON con:\n"
    "- «participantes»: SOLO quienes hablan en el episodio (presentador e invitados), como mucho 6. Los invitados "
    "suelen estar en el título («con …»). Escribe los nombres como en el título o la descripción, porque la "
    "transcripción se equivoca con los nombres. «papel»: presentador, invitado o colaborador. No pongas aquí a "
    "gente de la que solo se habla, ni marcas ni personajes.\n"
    "- «mencionados»: como mucho 10 personas de las que más se habla (actores, directores, famosos).\n"
    "- «resumen_breve»: 2 o 3 frases concretas que digan de qué va el episodio (el tema del título y lo más "
    "destacado), sin frases genéricas como «exploran una variedad de temas».\n"
    "- «resumen_extenso»: de 3 a 6 párrafos cortos que recorran TODO el episodio en orden, del principio al "
    "final, con ejemplos concretos."
)


def clock(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def parse_clock(text: str) -> float | None:
    m = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text or "")
    if not m:
        return None
    a, b, c = m.groups()
    return int(a) * 3600 + int(b) * 60 + int(c) if c is not None else int(a) * 60 + int(b)


def blocks(segments: list[dict], seconds: float = BLOCK_SECONDS) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    cur: list[str] = []
    start = 0.0
    size = 0
    for s in segments:
        text = str(s.get("text", "")).strip()
        if not text:
            continue
        t0 = float(s.get("start", 0))
        if cur and (t0 - start >= seconds or size + len(text) > MAX_BLOCK_CHARS):
            out.append((start, " ".join(cur)))
            cur, size = [], 0
        if not cur:
            start = t0
        cur.append(text)
        size += len(text) + 1
    if cur:
        out.append((start, " ".join(cur)))
    return out


def summarize(llm, podcast_title: str, episode_title: str, description: str, segments: list[dict],
              language: str = "es", cancel: CancelToken | None = None, author: str = "",
              progress: Callable[[float | None, str], None] | None = None) -> dict:
    lang = LANG_NAMES.get((language or "es")[:2], "castellano")
    parts = blocks(segments)
    if not parts:
        raise ValueError("transcripción vacía")
    notes: list[str] = []
    topics: list[dict] = []  # un tema por bloque de 10 min: cubre todo el episodio
    for k, (start, text) in enumerate(parts):
        pause.wait_if_paused(cancel)  # en pausa, el resumen espera entre bloques
        if cancel is not None and cancel.cancelled:
            raise CancelledError()
        if progress:
            progress(k / (len(parts) + 1), tr("Resumiendo: bloque {v} de {v2}", v=k + 1, v2=len(parts)))
        try:
            r = llm.chat_json(BLOCK_SYSTEM.format(lang=lang), f"Minuto {clock(start)}.\n\n{text}", BLOCK_SCHEMA)
        except Exception as exc:  # noqa: BLE001 - un bloque fallido no tumba el resumen
            log.warning("Resumen del bloque %s: %s", k, exc)
            continue
        first = next((str(t).strip() for t in r.get("temas") or [] if str(t).strip()), "")
        if first and _norm(first) not in {_norm(t["title"]) for t in topics}:
            topics.append({"start": start, "title": first[:120]})
        temas = ", ".join(str(t) for t in (r.get("temas") or [])[:3])
        nombres = ", ".join(str(t) for t in (r.get("nombres") or [])[:5])
        notes.append(f"[{clock(start)}] {str(r.get('resumen', '')).strip()} Temas: {temas}. Nombres: {nombres}.")
    if not notes:
        raise RuntimeError("ningún bloque se ha podido resumir")
    if cancel is not None and cancel.cancelled:
        raise CancelledError()
    if progress:
        progress(len(parts) / (len(parts) + 1), tr("Resumiendo: resultado final"))
    user = (f"Podcast: {podcast_title}\nAutor del canal: {author or 'desconocido'}\nEpisodio: {episode_title}\n"
            f"Descripción oficial: {description[:1500]}\n\n"
            "Notas por bloques:\n" + "\n".join(notes))
    r = llm.chat_json(FINAL_SYSTEM.format(lang=lang), user, FINAL_SCHEMA)
    people = merge_participants(r.get("participantes") or [], guests_from_title(episode_title), segments)
    mentioned = [str(m).strip() for m in (r.get("mencionados") or []) if str(m).strip()
                 and _norm(str(m)) not in {_norm(p["name"]) for p in people}][:10]
    return {"v": SUMMARY_VERSION, "participants": people, "mentioned": mentioned, "short": str(r.get("resumen_breve", "")).strip(),
            "long": str(r.get("resumen_extenso", "")).strip(), "topics": topics,
            "model": getattr(llm, "model", ""), "language": language}


def local_llm(settings: Settings):
    from mis.engines.llm import LocalLLM
    from mis.engines.translator import OllamaClient

    llm = LocalLLM(OllamaClient(settings.ollama_url, timeout=900), settings.resolved_analysis_model())
    llm.ensure_installed()
    return llm


def _norm(text: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", text or "")
    return re.sub(r"\s+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip().lower()


def guests_from_title(title: str) -> list[str]:
    """Invitados que el propio título anuncia: «… , con Paco Fox y Javier Arriola»."""
    m = re.search(r"\bcon\s+(.+)$", title or "")
    if not m:
        return []
    out = []
    for part in re.split(r",|\s+y\s+|\s+e\s+|\s+&\s+", m.group(1)):
        name = part.strip(" .\"'«»")
        if name and name[0].isupper() and len(name.split()) <= 4:
            out.append(name)
    return out


def merge_participants(model_people: list[dict], guests: list[str], segments: list[dict]) -> list[dict]:
    """Invitados del título (fiables) + los que propone el modelo si su nombre sale en la transcripción."""
    text = _norm(" ".join(str(s.get("text", "")) for s in segments))
    people = [{"name": g, "role": "invitado"} for g in guests]
    known = {_norm(g) for g in guests}
    for p in model_people:
        name = str(p.get("nombre", "")).strip()
        role = _norm(str(p.get("papel", "")))
        if not name or "mencion" in role or _norm(name) in known:
            continue
        last = _norm(name).split()[-1]
        if len(last) < 3 or text.count(last) < 3:  # nombre que apenas aparece: probablemente inventado o mal oído
            continue
        known.add(_norm(name))
        people.append({"name": name, "role": role or "colaborador"})
    return people[:6]


def summary_text(s: dict) -> str:
    """Texto plano para el buscador y el TXT."""
    people = ", ".join(p["name"] + (f" ({p['role']})" if p.get("role") else "") for p in s.get("participants", []))
    mentioned = ", ".join(s.get("mentioned", []))
    topics = " · ".join(t["title"] for t in s.get("topics", []))
    return "\n".join(x for x in (people, mentioned, s.get("short", ""), s.get("long", ""), topics) if x)


__all__ = ["guests_from_title", "merge_participants", "summarize", "blocks", "local_llm", "summary_text", "clock", "parse_clock"]
