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


def main() -> int:
    m = nmt.find("en", "ca")
    t = time.time()
    nmt.download_model(m, progress=None)
    print(f"Descarga: {time.time() - t:.0f} s")
    segs = [Segment(a, b, c) for a, b, c in LINES]
    cfg = TranslationConfig(model="", source_lang="en", target_lang="ca", spellcheck=False)
    t = time.time()
    out = nmt.NMTTranslator(Settings(), m).translate(SubtitleDocument(segs, "en"), cfg, on_log=print)
    print(f"Traducción: {time.time() - t:.1f} s (incluye cargar el modelo)")
    for s, o in zip(segs, out.segments):
        print(f"EN  {s.text}\nCA  {o.text}" + (f"   [{', '.join(o.flags)}]" if o.flags else "") + "\n")
    return 0 if all(o.text.strip() for o in out.segments) else 1


if __name__ == "__main__":
    sys.exit(main())
