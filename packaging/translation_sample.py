"""Muestra de traducción real inglés → catalán con Aina (se ejecuta en la CI).

Descarga el modelo, traduce unos subtítulos de ejemplo tal como llegan de
Whisper (frases partidas entre segmentos) y muestra original y traducción
para revisar la calidad a ojo. Uso: python packaging/translation_sample.py
"""

from __future__ import annotations

import sys
import time

from mis.core.config import Settings
from mis.engines import nmt
from mis.engines.translator import TranslationConfig
from mis.subtitles.model import Segment, SubtitleDocument

LINES = [
    (0.0, 3.0, "In case anyone is wondering what kind of senator James Talarico will be,"),
    (3.0, 6.5, "here he is reading the Bible to a room full of Republicans."),
    (6.5, 9.0, "What is the fourth commandment?"),
    (9.0, 12.5, "Keep the Sabbath part of keeping the"),
    (12.5, 15.8, "Sabbath holy is not working on the"),
    (15.8, 17.0, "Sabbath. That is that is. Yeah."),
    (17.5, 21.0, "And we're scheduled to give this bill a final vote on what day of the week?"),
    (21.0, 23.0, "It's Saturday."),
    (24.0, 28.0, "I'm not gonna lie, the numbers this quarter were way better than we expected,"),
    (28.0, 31.0, "but we still need to cut costs before the audit kicks off next month."),
    (31.0, 34.0, "She told me she'd been working on it for three years and it finally paid off."),
    (34.0, 37.0, "You can't just walk in here and threaten him like that."),
]


BOOK_URL = "https://github.com/IDPF/epub3-samples/releases/download/20230704/childrens-literature.epub"


def book_sample(tgt: str = "ca") -> int:
    """Traduce un libro real de dominio público (≈55.000 palabras) y mide el tiempo."""
    import tempfile
    import zipfile
    from pathlib import Path

    from lxml import etree

    from mis.core.download import download
    from mis.engines import booktrans, epub

    tmp = Path(tempfile.mkdtemp())
    src = download(BOOK_URL, tmp / "childrens-literature.epub")
    dest = tmp / f"childrens-literature.{tgt}.epub"
    t = time.time()
    stats = booktrans.translate_book(Settings(), src, dest, tgt, tmp / "work", log=print)
    secs = time.time() - t
    words = sum(len(u.plain.split()) for u in epub.Book(src).units)
    print(f"Libro traducido en {secs / 60:.1f} min ({words} palabras, {words / secs:.0f} palabras/s). {stats}")
    with zipfile.ZipFile(dest) as z:
        for n in z.namelist():
            if n.endswith((".xhtml", ".html", ".ncx", ".opf")):
                etree.fromstring(z.read(n))  # XML bien formado
    a, b = epub.Book(src), epub.Book(dest)
    assert len(a.units) == len(b.units), "el libro traducido debe tener las mismas unidades"
    shown = 0
    for ua, ub in zip(a.units, b.units):
        if ua.kind == "p" and 80 < len(ua.plain) < 260 and shown < 8:
            print(f"EN  {ua.text}\n{tgt.upper()}  {ub.text}\n")
            shown += 1
    return 0 if stats["failed"] == 0 else 1


def main() -> int:
    tgt = "es" if "--es" in sys.argv else "ca"
    if "--book" in sys.argv:
        m = nmt.find("en", tgt)
        if not nmt.model_ready(m):
            nmt.download_model(m)
        return book_sample(tgt)
    m = nmt.find("en", tgt)
    t = time.time()
    d = nmt.download_model(m, progress=None)
    size = sum(f.stat().st_size for f in d.iterdir()) / 1e6
    print(f"Descarga y preparación de {m.label}: {time.time() - t:.0f} s · {size:.0f} MB en disco · {nmt.info(m)}")
    segs = [Segment(a, b, c) for a, b, c in LINES]
    cfg = TranslationConfig(model="", source_lang="en", target_lang=tgt, spellcheck=False)
    t = time.time()
    out = nmt.NMTTranslator(Settings(), m).translate(SubtitleDocument(segs, "en"), cfg, on_log=print)
    print(f"Traducción: {time.time() - t:.1f} s (incluye cargar el modelo)")
    for s, o in zip(segs, out.segments):
        print(f"EN  {s.text}\n{tgt.upper()}  {o.text}" + (f"   [{', '.join(o.flags)}]" if o.flags else "") + "\n")
    return 0 if all(o.text.strip() for o in out.segments) else 1


if __name__ == "__main__":
    sys.exit(main())
