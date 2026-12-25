"""Traducción de libros (EPUB) en local, párrafo a párrafo y reanudable.

Motores, los mismos que para subtítulos:

- **Aina** (traductor especializado) cuando existe para ese par de idiomas y
  está descargado: rápido (minutos por libro). Traduce frase a frase; el
  formato en línea se recoloca buscando la traducción del tramo.
- **Modelo de Ollama** (p. ej. ``gemma3:4b``) para el resto: se le pasan
  párrafos enteros con el anterior como contexto, el glosario y las marcas de
  formato ``⟦n⟧`` para que las conserve. Lento en CPU (horas por libro).

Cada párrafo traducido se guarda al momento en ``progress.<idioma>.jsonl``:
si se cancela o se apaga el equipo, al reanudar se continúa donde se quedó.
"""

from __future__ import annotations
from mis.i18n import tr

import hashlib
import json
import re
from pathlib import Path
from typing import Callable

from mis.core import languages
from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.errors import CancelledError, MISError, TranslationError
from mis.engines import epub, nmt

ProgressCb = Callable[[float | None, str], None]

SCHEMA = {
    "type": "object",
    "properties": {"translations": {"type": "array", "items": {
        "type": "object", "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
        "required": ["id", "text"]}}},
    "required": ["translations"],
}

_SENT = re.compile(r"([.!?…][\"'”’)\]]*)\s+(?=[\"'“‘(\[¿¡]*[A-ZÀ-ÖØ-Þ0-9])")
_ABBR = re.compile(r"(?:^|\s)(?:Mr|Mrs|Ms|Dr|Prof|St|Sr|Sra|Jr|Mt|vs|etc|No|Vol|pp?|[A-Z])\.$")


def split_sentences(text: str, max_chars: int = 450) -> list[str]:
    """Frases de un párrafo (los traductores especializados trabajan frase a frase)."""
    raw = [p.strip() for p in _SENT.sub("\\1\n", text).split("\n") if p.strip()]
    parts: list[str] = []
    for p in raw:  # «Mr. Smith», «J. R. R. Tolkien»: no son fin de frase
        if parts and _ABBR.search(parts[-1]):
            parts[-1] += " " + p
        else:
            parts.append(p)
    out: list[str] = []
    for p in parts:
        while len(p) > max_chars:  # frase larguísima: cortar en una pausa
            cut = max(p.rfind(", ", 0, max_chars), p.rfind("; ", 0, max_chars), p.rfind(" ", 0, max_chars))
            if cut <= 0:
                break
            out.append(p[:cut + 1].strip())
            p = p[cut + 1:].strip()
        out.append(p)
    return out or [text]


class _Core:
    """Unidad sin las marcas que la envuelven entera (se reponen al guardar)."""

    def __init__(self, unit: epub.Unit) -> None:
        self.unit = unit
        self.id = unit.id
        self.pre, self.text, self.post = epub.peel(unit.text)
        self.plain = unit.plain
        self.has_markup = bool(epub.MARK.search(self.text))

    def wrap(self, translated: str) -> str:
        return f"{self.pre}{translated}{self.post}"


_OPEN, _CLOSE = "\"“«‘'", "\"”»’'"


def restore_quotes(source: str, translated: str, tgt: str = "") -> str:
    """Repone las comillas de diálogo que el traductor especializado suele perder en los extremos
    de la frase, y quita los signos de apertura (¿ ¡) que no existen en catalán."""
    t = translated.strip()
    if tgt == "ca":
        t = t.replace("¡", "").replace("¿", "")
    if not t:
        return t
    src = source.strip()
    if src[:1] in _OPEN:
        # el traductor a veces cambia la comilla inicial por una raya de diálogo («—¿Qué…»): se
        # conserva el estilo del original (comillas) para no mezclar los dos en el mismo libro
        t = re.sub(r"^([\"“«]?)\s*[—–-]+\s*(?=[¿¡\w])", r"\1", t)
    if src[:1] in _OPEN and t[:1] not in _OPEN:
        t = src[0] + t
    m = re.search(r"([\"”»’'])([.,;:!?…]*)$", src)
    n_quotes = len(re.findall(r"[\"“”«»]", src))
    outer = src[:1] in _OPEN or n_quotes % 2 == 1  # cierra una cita que abarca la frase (o viene de antes)
    if m and outer and not re.search(r"[\"”»’'][.,;:!?…]*$", t):
        # comilla de cierre al final («…head." » o «…reward",»): se coloca igual que en el original
        end = re.search(r"[.,;:!?…]*$", t).group(0)
        body = t[: len(t) - len(end)]
        t = (body + end + m.group(1)) if not m.group(2) else (body + m.group(1) + (end or m.group(2)))
    return t


# ---------------------------------------------------------------------------
# Diálogos: el traductor especializado pierde o cambia las comillas que van en
# medio de la frase. Se separa el párrafo en tramos (lo dicho / la narración),
# se traduce cada tramo sin comillas y se vuelven a poner las del original.
# ---------------------------------------------------------------------------

_PAIRS = {"“": "”", "«": "»", '"': '"'}
_GLUE = ",.;:!?…"


def dialogue_segments(text: str) -> list[tuple[str, str, str]] | None:
    """Tramos ``(apertura, texto, cierre)`` de un párrafo; la narración lleva apertura y cierre
    vacíos. ``None`` si no hay comillas dobles o no cuadran (se traduce entonces como antes)."""
    if not any(q in text for q in _PAIRS):
        return None
    segs: list[tuple[str, str, str]] = []
    i, n, buf = 0, len(text), ""
    while i < n:
        ch = text[i]
        if ch in _PAIRS:
            close = _PAIRS[ch]
            j = text.find(close, i + 1)
            if ch == '"' and j < 0:
                return None  # comilla recta suelta: no se sabe si abre o cierra
            if buf.strip():
                segs.append(("", buf.strip(), ""))
            buf = ""
            if j < 0:  # la cita sigue en el párrafo siguiente: sin cierre
                inner, end = text[i + 1:], n
                closing = ""
            else:
                inner, end, closing = text[i + 1:j], j + 1, close
            if any(q in inner for q in "“«"):
                return None  # citas anidadas
            if inner.strip():
                segs.append((ch, inner.strip(), closing))
            i = end
            continue
        if ch in "”»":
            return None  # cierre sin apertura (viene del párrafo anterior)
        buf += ch
        i += 1
    if buf.strip():
        segs.append(("", buf.strip(), ""))
    return segs if any(s[0] for s in segs) else None


def _fit_fragment(source: str, translated: str) -> str:
    """Ajusta la traducción de un tramo suelto al papel que tenía en la frase original."""
    t = translated.strip()
    if not t:
        return t
    src = source.strip()
    end = src[-1]
    if end in ",;:":  # «…come,» → la coma del original, no el punto que añade el traductor
        t = t.rstrip(".,;: ") + end
    elif end.isalnum():
        t = t.rstrip(". ")
    lead = len(t) - len(t.lstrip("¿¡"))
    if src[0].islower() and t[lead:lead + 1].isupper():
        word = re.match(r"\w+", t[lead:])
        if not (word and re.search(rf"\b{re.escape(word.group(0))}\b", src)):  # no es un nombre propio
            t = t[:lead] + t[lead].lower() + t[lead + 1:]
    return t


def join_dialogue(parts: list[tuple[str, str, str]], tgt: str = "") -> str:
    """Une los tramos ya traducidos con las comillas del original. En castellano y catalán la
    coma y el punto van detrás de la comilla de cierre («…venido”, dijo»)."""
    out = ""
    for opening, text, closing in parts:
        text = text.strip()
        if not text:
            continue
        if opening:
            tail = ""
            if closing and tgt in ("es", "ca") and text[-1] in ",." and not text.endswith("..."):
                tail, text = text[-1], text[:-1].rstrip()
            piece = f"{opening}{text}{closing}{tail}"
        else:
            piece = text
        if out and not (piece[0] in _GLUE and out[-1] in "”»\""):
            if piece[0] in _GLUE:
                out = out.rstrip()
            else:
                out += " "
        out += piece
    return out


def _strip_quotes(text: str, start: bool) -> str:
    """Comillas o rayas que el traductor pone por su cuenta en el borde de un tramo."""
    return re.sub(r"^[\"“”«»—–-]+\s*(?=[¿¡\w])", "", text) if start else re.sub(r"[\"“”«»]+$", "", text).rstrip()


def tidy(text: str, tgt: str = "") -> str:
    """Espacios sobrantes que deja el traductor («Hale , y»)."""
    t = " ".join(text.split())
    if tgt != "fr":  # en francés el espacio antes de ; : ! ? es correcto
        t = re.sub(r"\s+([,.;:!?…])", r"\1", t)
    if tgt == "ca":
        t = t.replace("¡", "").replace("¿", "")
    return t


def unit_key(unit) -> str:
    """Clave por contenido: el mismo texto (p. ej. un título y su entrada en el índice) se traduce una vez."""
    core = unit if isinstance(unit, _Core) else _Core(unit)
    return hashlib.sha1(core.text.encode("utf-8")).hexdigest()[:16]


class Progress:
    """Traducciones ya hechas (por contenido del párrafo), en un JSONL que solo crece."""

    def __init__(self, path: Path, signature: str) -> None:
        self.path = path
        self.signature = signature
        self.done: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # última línea a medias tras un corte
                if rec.get("sig") == signature and "k" in rec:
                    self.done[rec["k"]] = rec

    def get(self, unit) -> dict | None:
        return self.done.get(unit_key(unit))

    def add(self, unit, text: str, flags: list[str]) -> None:
        rec = {"sig": self.signature, "k": unit_key(unit), "t": text, "f": flags}
        self.done[rec["k"]] = rec
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def system_prompt(src: str | None, tgt: str, title: str, glossary: list[tuple[str, str]], markers: bool) -> str:
    lines = [
        f"You are a professional literary translator. Translate the paragraphs of the book \"{title}\" "
        f"from {languages.english_name(src) if src else 'the source language'} into {languages.english_name(tgt)}.",
        "Rules:",
        "- Translate faithfully and naturally, as a published translation would read. Keep the author's tone, "
        "register and paragraph structure. Do not summarise, omit or add anything.",
        "- Use the typographic conventions of the target language (quotation marks, dialogue dashes).",
        "- Keep proper names unless they have an established translation. Keep numbers exactly.",
        "- 'context' is the previous paragraph, for reference only: do not translate it.",
        "- Return JSON: {\"translations\": [{\"id\": <same id>, \"text\": <translation>}]} with one entry per item, "
        "in the same order.",
    ]
    if markers:
        lines.append("- Some texts contain formatting marks like ⟦1⟧…⟦/1⟧ or ⟦2/⟧. Copy every mark exactly, "
                     "wrapping the words that correspond to the original ones. Never translate, drop or add marks.")
    if glossary:
        lines.append("Mandatory glossary (source => target):")
        lines += [f"- {a} => {b}" for a, b in glossary]
    return "\n".join(lines)


class BookTranslator:
    def __init__(self, settings: Settings, src: str | None, tgt: str, title: str = "",
                 glossary: list[tuple[str, str]] | None = None, client=None) -> None:
        self.settings = settings
        self.src, self.tgt, self.title = src, tgt, title
        self.glossary = list(glossary or [])
        self.engine, self.model = nmt.choose(settings, src, tgt, books=True)
        self._client = client
        self.stats = {"units": 0, "reused": 0, "markup_projected": 0, "failed": 0}

    @property
    def label(self) -> str:
        return self.model.label if self.engine == nmt.ENGINE_NMT else f"{self.settings.ollama_model} (Ollama)"

    @property
    def signature(self) -> str:
        if self.engine == nmt.ENGINE_NMT:
            ident = [self.model.repo, nmt.info(self.model).get("revision")]
        else:
            ident = [self.settings.ollama_model, self.settings.translation_temperature]
        return hashlib.sha1(json.dumps([self.engine, ident, self.src, self.tgt, self.glossary],
                                       ensure_ascii=False).encode()).hexdigest()[:12]

    def check_ready(self) -> None:
        if self.engine == nmt.ENGINE_NMT:
            nmt.NMTTranslator(self.settings, self.model).check_ready()
        else:
            from mis.engines.translator import Translator

            Translator(self.settings).check_ready(self.settings.ollama_model)

    @property
    def client(self):
        if self._client is None:
            from mis.engines.translator import OllamaClient

            self._client = OllamaClient(self.settings.ollama_url, timeout=max(600, self.settings.translation_timeout_s))
        return self._client

    # ------------------------------------------------------------------
    def translate(self, units: list[epub.Unit], progress_file: Path, cancel: CancelToken | None = None,
                  progress: ProgressCb | None = None, log: Callable[[str], None] | None = None) -> dict[str, str]:
        store = Progress(progress_file, self.signature)
        self.stats = {"units": len(units), "reused": 0, "markup_projected": 0, "failed": 0}
        cores = [_Core(u) for u in units]
        pending, seen = [], set()
        for u in cores:
            k = unit_key(u)
            if store.get(u) is not None:
                self.stats["reused"] += 1
            elif k not in seen:  # párrafos repetidos (p. ej. títulos en el índice) se traducen una vez
                seen.add(k)
                pending.append(u)
        if log and self.stats["reused"]:
            log(tr("Se reutilizan {v} párrafos ya traducidos.", v = self.stats['reused']))
        total_chars = sum(len(u.plain) for u in pending) or 1
        done_chars = 0

        def tick(n_chars: int) -> None:
            nonlocal done_chars
            done_chars += n_chars
            if progress:
                progress(min(1.0, done_chars / total_chars),
                         tr("Traduciendo el libro · {v} %", v = done_chars * 100 // total_chars))

        if self.engine == nmt.ENGINE_NMT:
            self._run_nmt(pending, store, cancel, tick)
        else:
            self._run_llm(units, pending, store, cancel, tick, log)
        out = {}
        for u in cores:
            rec = store.get(u)
            if rec is not None:
                out[u.id] = u.wrap(rec["t"])
        return out

    # --- traductor especializado ------------------------------------------
    def _run_nmt(self, pending, store, cancel, tick) -> None:
        engine = nmt.NMTTranslator(self.settings, self.model)
        for start in range(0, len(pending), 24):
            if cancel is not None and cancel.cancelled:
                raise CancelledError()
            chunk = pending[start:start + 24]
            sents: list[str] = []
            plans: list[list] = []  # por párrafo: tramos (apertura, cierre, índices de sus frases)
            span_src: list[str] = []
            for u in chunk:
                text = u.plain
                for a, b in self.glossary:
                    text = nmt._term_re(a).sub(b, text)
                found = dialogue_segments(text)
                segs = found or [("", text, "")]
                plan = []
                for opening, seg, closing in segs:
                    idx = []
                    for s in split_sentences(seg):
                        idx.append(len(sents))
                        sents.append(s)
                    plan.append((opening, closing, idx, found is not None))
                plans.append(plan)
                if u.has_markup:
                    span_src += [s for s in epub.top_level_spans(u.text) if s not in span_src]
            got = engine.translate_texts(sents + span_src, cancel)
            spans = dict(zip(span_src, got[len(sents):]))
            texts = []
            for plan in plans:
                parts = []
                for opening, closing, idx, split in plan:
                    if split:  # tramo de un diálogo: sin comillas propias, ajustado a su sitio
                        done = [tidy(got[k], self.tgt) for k in idx]
                        if done:
                            done[0] = _strip_quotes(done[0], start=True)
                            done[-1] = _strip_quotes(done[-1], start=False)
                            done = [_fit_fragment(sents[k], d) for k, d in zip(idx, done)]
                    else:
                        done = [tidy(restore_quotes(sents[k], got[k], self.tgt), self.tgt) for k in idx]
                    parts.append((opening, " ".join(d for d in done if d), closing))
                texts.append(join_dialogue(parts, self.tgt) if plan and plan[0][3] else (parts[0][1] if parts else ""))
            for u, t in zip(chunk, texts):
                flags = []
                if u.has_markup:
                    t = epub.project_markers(u.text, t, spans)
                    self.stats["markup_projected"] += 1
                if not t.strip():
                    t, flags = u.text, ["sin traducir"]
                    self.stats["failed"] += 1
                store.add(u, t, flags)
                tick(len(u.plain))

    # --- modelo de lenguaje -----------------------------------------------
    def _batches(self, pending: list, max_chars: int = 1600, max_items: int = 8):
        cur, size = [], 0
        for u in pending:
            if cur and (size + len(u.text) > max_chars or len(cur) >= max_items):
                yield cur
                cur, size = [], 0
            cur.append(u)
            size += len(u.text)
        if cur:
            yield cur

    def _ask(self, items: list, context: str) -> dict[int, str]:
        markers = any(u.has_markup for u in items)
        user = {"context": context[-600:], "items": [{"id": i, "text": u.text} for i, u in enumerate(items)]}
        data = self.client.chat_json(self.settings.ollama_model,
                                     system_prompt(self.src, self.tgt, self.title, self.glossary, markers),
                                     json.dumps(user, ensure_ascii=False), SCHEMA,
                                     self.settings.translation_temperature,
                                     num_ctx=8192)
        out = {}
        for it in data.get("translations", []) if isinstance(data, dict) else []:
            try:
                out[int(it["id"])] = str(it["text"]).strip()
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def _run_llm(self, units, pending, store, cancel, tick, log) -> None:
        index = {u.id: i for i, u in enumerate(units)}
        for batch in self._batches(pending):
            if cancel is not None and cancel.cancelled:
                raise CancelledError()
            first = index.get(batch[0].id, 0)
            context = units[first - 1].plain if first > 0 else ""
            try:
                got = self._ask(batch, context)
            except TranslationError:
                got = {}
            for i, u in enumerate(batch):
                t = got.get(i, "")
                if not self._acceptable(u, t):  # reintento individual
                    if cancel is not None and cancel.cancelled:
                        raise CancelledError()
                    try:
                        t = self._ask([u], context).get(0, "")
                    except TranslationError:
                        t = ""
                flags: list[str] = []
                if not t.strip() or self._runaway(u, t):
                    t, flags = u.text, ["sin traducir"]
                    self.stats["failed"] += 1
                    if log:
                        log(tr("Aviso: no se ha podido traducir un párrafo («{v}…»); se deja en el original.", v = u.plain[:60]))
                elif u.has_markup and not epub.valid_markers(u.text, t):
                    t = epub.project_markers(u.text, epub.strip_markers(t))
                    self.stats["markup_projected"] += 1
                elif not u.has_markup:
                    t = epub.strip_markers(t)
                store.add(u, t, flags)
                tick(len(u.plain))

    @staticmethod
    def _runaway(u, t: str) -> bool:
        """Respuesta desproporcionada (el modelo ha divagado o ha repetido)."""
        a, b = len(u.plain), len(epub.strip_markers(t))
        return b > max(60, a * 3) or (a > 80 and b < a * 0.25)

    def _acceptable(self, u, t: str) -> bool:
        return bool(t.strip()) and not self._runaway(u, t)


def translate_book(settings: Settings, source: Path, dest: Path, tgt: str, work_dir: Path,
                   src: str | None = None, glossary: list[tuple[str, str]] | None = None,
                   cancel: CancelToken | None = None, progress: ProgressCb | None = None,
                   log: Callable[[str], None] | None = None, client=None) -> dict:
    """Traduce ``source`` (EPUB) a ``tgt`` y escribe ``dest``. Devuelve estadísticas."""
    book = epub.Book(source)
    try:
        src = src or book.language
        if src == tgt:
            raise MISError(tr("El libro ya está en {v}.", v = languages.name(tgt)),
                           hint=tr("Elige otro idioma de destino o indica el idioma original en las opciones."))
        bt = BookTranslator(settings, src, tgt, book.title, glossary, client)
        bt.check_ready()
        if log:
            words = sum(len(u.plain.split()) for u in book.units)
            log(f"«{book.title}»: {len(book.units)} párrafos y títulos, unas {words:,} palabras. ".replace(",", ".")
                + tr("Traducción de {v} a {v2} con {label} (local).", v = languages.name(src), v2 = languages.name(tgt), label = bt.label))
        translations = bt.translate(book.units, work_dir / f"progress.{tgt}.jsonl", cancel, progress, log)
        book.apply(translations)
        book.set_language(tgt)
        book.save(dest)
        return {**bt.stats, "engine": bt.label, "source_language": src, "title": book.title}
    finally:
        book.close()
