"""Lectura y escritura de SRT, VTT, TXT y JSON, más utilidades de legibilidad."""

from __future__ import annotations

import html
import re
from pathlib import Path

from mis.subtitles.model import Segment, SubtitleDocument

# ---------------------------------------------------------------------------
# Tiempos
# ---------------------------------------------------------------------------

_TS = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})")


def parse_timestamp(text: str) -> float:
    m = _TS.fullmatch(text.strip())
    if not m:
        raise ValueError(f"Marca de tiempo no válida: {text!r}")
    h, mnt, s, ms = m.groups()
    frac = int(ms.ljust(3, "0"))
    return int(h or 0) * 3600 + int(mnt) * 60 + int(s) + frac / 1000.0


def format_timestamp(seconds: float, sep: str = ",", always_hours: bool = True) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    if always_hours or h:
        return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"
    return f"{m:02d}:{s:02d}{sep}{ms:03d}"


def parse_clock_input(text: str) -> float | None:
    """Tiempo escrito por el usuario: «83», «83,5», «1:23», «01:02:03.5». Vacío = None.

    Lanza ValueError si no se entiende.
    """
    t = (text or "").strip().replace(",", ".")
    if not t:
        return None
    parts = t.split(":")
    if len(parts) > 3 or any(p == "" for p in parts):
        raise ValueError(f"Tiempo no válido: {text!r}")
    try:
        nums = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"Tiempo no válido: {text!r}") from exc
    if any(n < 0 for n in nums) or any(n >= 60 for n in nums[1:]):
        raise ValueError(f"Tiempo no válido: {text!r}")
    secs = 0.0
    for n in nums:
        secs = secs * 60 + n
    return secs


def format_clock_precise(seconds: float) -> str:
    """h:mm:ss.d o m:ss.d para campos editables."""
    total = max(0.0, seconds)
    h, rem = divmod(int(total), 3600)
    m, s = divmod(rem, 60)
    frac = int(round((total - int(total)) * 10)) % 10
    base = f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"
    return base + (f".{frac}" if frac else "")


def format_clock(seconds: float) -> str:
    """hh:mm:ss para mostrar en la interfaz."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"


# ---------------------------------------------------------------------------
# Lectura
# ---------------------------------------------------------------------------

_ARROW = re.compile(r"^\s*(\S+)\s+-->\s+(\S+)(.*)$")
_TAG = re.compile(r"<[^>]+>")
_ASS_OVERRIDE = re.compile(r"\{\\[^}]*\}")


def read_text_file(path: Path) -> str:
    data = Path(path).read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _clean_cue_text(lines: list[str]) -> str:
    text = "\n".join(lines)
    text = _TAG.sub("", text)
    text = _ASS_OVERRIDE.sub("", text)
    text = html.unescape(text)
    out = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in out if ln)


def _blocks(text: str) -> list[list[str]]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [b.split("\n") for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]


def parse_srt(text: str) -> list[Segment]:
    segments: list[Segment] = []
    for block in _blocks(text):
        idx = next((i for i, ln in enumerate(block) if "-->" in ln), None)
        if idx is None:
            continue
        m = _ARROW.match(block[idx])
        if not m:
            continue
        try:
            start, end = parse_timestamp(m.group(1)), parse_timestamp(m.group(2))
        except ValueError:
            continue
        body = _clean_cue_text(block[idx + 1 :])
        if body:
            segments.append(Segment(start, max(end, start), body))
    return segments


def parse_vtt(text: str) -> list[Segment]:
    raw: list[Segment] = []
    for block in _blocks(text):
        head = block[0].strip()
        if head.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            # La cabecera puede compartir bloque con el primer cue si no hay línea en blanco.
            if not any("-->" in ln for ln in block[1:]) or head.startswith(("NOTE", "STYLE", "REGION")):
                continue
        idx = next((i for i, ln in enumerate(block) if "-->" in ln), None)
        if idx is None:
            continue
        m = _ARROW.match(block[idx])
        if not m:
            continue
        try:
            start, end = parse_timestamp(m.group(1)), parse_timestamp(m.group(2))
        except ValueError:
            continue
        body = _clean_cue_text(block[idx + 1 :])
        if body:
            raw.append(Segment(start, max(end, start), body))
    return _dedupe_rolling(raw)


def _dedupe_rolling(segments: list[Segment]) -> list[Segment]:
    """Elimina la duplicación típica de los subtítulos automáticos de YouTube.

    En esos VTT cada cue repite la línea del cue anterior y existen cues de
    ~10 ms que solo congelan el texto. Se conservan únicamente las líneas nuevas.
    """
    out: list[Segment] = []
    prev_lines: list[str] = []
    for seg in segments:
        lines = seg.text.split("\n")
        if prev_lines and seg.duration() < 0.05 and lines == prev_lines[-len(lines):]:
            continue
        new_lines = list(lines)
        while new_lines and prev_lines and new_lines[0] in prev_lines:
            new_lines.pop(0)
        if not new_lines:
            if out:
                out[-1].end = max(out[-1].end, seg.end)
            continue
        out.append(Segment(seg.start, seg.end, "\n".join(new_lines)))
        prev_lines = lines
    return out


def load_subtitles(path: Path) -> SubtitleDocument:
    path = Path(path)
    text = read_text_file(path)
    ext = path.suffix.lower()
    if ext == ".vtt" or text.lstrip().startswith("WEBVTT"):
        segs = parse_vtt(text)
    elif ext == ".srt":
        segs = parse_srt(text)
    elif ext == ".json":
        return SubtitleDocument.load_json(path)
    else:
        raise ValueError(f"Formato de subtítulos no admitido: {ext}")
    lang = _guess_lang_from_name(path)
    return SubtitleDocument(normalize(segs), lang, {"source": "import", "file": path.name})


def _guess_lang_from_name(path: Path) -> str | None:
    # Convención habitual: video.es.vtt / video.en-US.srt
    parts = path.name.split(".")
    if len(parts) >= 3:
        cand = parts[-2].lower().split("-")[0]
        if re.fullmatch(r"[a-z]{2}", cand):
            return cand
    return None


# ---------------------------------------------------------------------------
# Normalización y legibilidad
# ---------------------------------------------------------------------------

MIN_DURATION = 0.3


def normalize(segments: list[Segment]) -> list[Segment]:
    """Ordena, elimina vacíos y evita solapamientos sin perder texto."""
    segs = sorted((s for s in segments if s.text.strip()), key=lambda s: (s.start, s.end))
    out: list[Segment] = []
    for s in segs:
        s = Segment(max(0.0, s.start), max(s.end, s.start + MIN_DURATION), s.text.strip(), list(s.flags))
        if out and s.start < out[-1].end:
            # Recortar el anterior antes que mover el inicio del actual.
            out[-1].end = max(out[-1].start + 0.05, s.start)
        out.append(s)
    return out


def wrap_text(text: str, max_chars: int = 42, max_lines: int = 2) -> str:
    """Reparte el texto en líneas equilibradas de como máximo ``max_chars``.

    Si no cabe en ``max_lines``, se devuelven más líneas (nunca se pierde texto);
    ``resegment`` se encarga de dividir los segmentos demasiado largos.
    """
    words = " ".join(text.split()).split(" ")
    if not words or words == [""]:
        return ""
    flat = " ".join(words)
    if len(flat) <= max_chars:
        return flat
    n_lines = max(2, -(-len(flat) // max_chars))
    target = len(flat) / n_lines
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if cur and (len(cand) > max_chars or (len(lines) < n_lines - 1 and len(cur) >= target)):
            lines.append(cur)
            cur = w
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return "\n".join(lines)


_SENTENCE_BREAK = re.compile(r"(?<=[.!?…;:,])\s+")


def resegment(
    segments: list[Segment], max_chars: int = 42, max_lines: int = 2, max_seconds: float = 7.0
) -> list[Segment]:
    """Divide segmentos demasiado largos repartiendo el tiempo por caracteres."""
    limit = max_chars * max_lines
    out: list[Segment] = []
    for seg in segments:
        text = " ".join(seg.text.split())
        if len(text) <= limit and seg.duration() <= max_seconds:
            out.append(Segment(seg.start, seg.end, text, list(seg.flags)))
            continue
        pieces = _split_text(text, limit)
        if seg.duration() > max_seconds and len(pieces) == 1 and len(text) > max_chars:
            pieces = _split_text(text, max(max_chars, len(text) // 2 + 1))
        total = sum(len(p) for p in pieces) or 1
        t = seg.start
        for i, piece in enumerate(pieces):
            dur = seg.duration() * len(piece) / total
            end = seg.end if i == len(pieces) - 1 else t + dur
            out.append(Segment(t, end, piece, list(seg.flags)))
            t = end
    return out


def _split_text(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    # Preferir cortes en signos de puntuación; si no, por palabras.
    chunks = _SENTENCE_BREAK.split(text)
    pieces: list[str] = []
    cur = ""
    for chunk in chunks:
        cand = f"{cur} {chunk}".strip()
        if len(cand) <= limit:
            cur = cand
            continue
        if cur:
            pieces.append(cur)
        if len(chunk) <= limit:
            cur = chunk
        else:
            words, cur = chunk.split(" "), ""
            for w in words:
                cand = f"{cur} {w}".strip()
                if cur and len(cand) > limit:
                    pieces.append(cur)
                    cur = w
                else:
                    cur = cand
    if cur:
        pieces.append(cur)
    # Equilibrar: evitar un último trozo diminuto.
    if len(pieces) >= 2 and len(pieces[-1]) < limit // 4:
        merged = f"{pieces[-2]} {pieces[-1]}"
        words = merged.split(" ")
        half = len(merged) / 2
        acc, left = 0, []
        for w in words:
            if acc >= half:
                break
            left.append(w)
            acc += len(w) + 1
        pieces[-2:] = [" ".join(left), " ".join(words[len(left):])]
        pieces = [p for p in pieces if p]
    return pieces


def chars_per_second(seg: Segment) -> float:
    d = seg.duration()
    return len(seg.text.replace("\n", "")) / d if d > 0 else float("inf")


# ---------------------------------------------------------------------------
# Escritura
# ---------------------------------------------------------------------------


def prepare_for_export(
    segments: list[Segment],
    *,
    max_chars: int = 42,
    max_lines: int = 2,
    split_long: bool = True,
    max_seconds: float = 7.0,
) -> list[Segment]:
    segs = normalize(segments)
    if split_long:
        segs = resegment(segs, max_chars, max_lines, max_seconds)
    return [Segment(s.start, s.end, wrap_text(s.text, max_chars, max_lines), list(s.flags)) for s in segs]


def to_srt(segments: list[Segment]) -> str:
    parts = []
    for i, s in enumerate(segments, 1):
        parts.append(f"{i}\n{format_timestamp(s.start)} --> {format_timestamp(s.end)}\n{s.text}\n")
    return "\n".join(parts)


def to_vtt(segments: list[Segment]) -> str:
    parts = ["WEBVTT\n"]
    for s in segments:
        text = s.text.replace("-->", "->")
        parts.append(f"{format_timestamp(s.start, '.')} --> {format_timestamp(s.end, '.')}\n{text}\n")
    return "\n".join(parts)


def to_txt(segments: list[Segment], paragraph_gap: float = 2.0, paragraph_chars: int = 700,
           speakers: list[str | None] | None = None) -> str:
    """Texto limpio en párrafos (sin marcas de tiempo); «Nombre: …» si se conocen los hablantes."""
    paragraphs: list[str] = []
    cur: list[str] = []
    cur_len = 0
    prev_end: float | None = None
    who: str | None = None

    def flush() -> None:
        if cur:
            paragraphs.append((f"{who}: " if who else "") + " ".join(cur))

    for i, s in enumerate(segments):
        text = " ".join(s.text.split())
        if not text:
            continue
        spk = speakers[i] if speakers and i < len(speakers) else None
        gap = (s.start - prev_end) if prev_end is not None else 0
        ends_sentence = bool(cur) and cur[-1][-1:] in ".!?…"
        if cur and (gap >= paragraph_gap or (cur_len >= paragraph_chars and ends_sentence)
                    or (speakers is not None and spk != who)):
            flush()
            cur, cur_len = [], 0
        if not cur:
            who = spk
        cur.append(text)
        cur_len += len(text) + 1
        prev_end = s.end
    flush()
    return "\n\n".join(paragraphs) + ("\n" if paragraphs else "")


def with_speaker_prefixes(segments: list[Segment], speakers: list[str | None]) -> list[Segment]:
    """Copia de los segmentos con «Nombre: » delante cuando cambia el hablante (para subtítulos)."""
    out, prev = [], None
    for i, s in enumerate(segments):
        spk = speakers[i] if i < len(speakers) else None
        text = s.text
        if spk and spk != prev:
            text = f"{spk}: {text.lstrip()}"
        if spk:
            prev = spk
        out.append(Segment(s.start, s.end, text, list(s.flags)))
    return out
