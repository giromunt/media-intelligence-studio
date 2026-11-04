from pathlib import Path

import pytest

from mis.subtitles import formats as f
from mis.subtitles.model import Segment, SubtitleDocument


def test_timestamps_roundtrip():
    assert f.parse_timestamp("01:02:03,450") == pytest.approx(3723.45)
    assert f.parse_timestamp("02:03.5") == pytest.approx(123.5)
    assert f.format_timestamp(3723.45) == "01:02:03,450"
    assert f.format_timestamp(0.0016, ".") == "00:00:00.002"
    assert f.format_clock(3725) == "1:02:05"


SRT = """﻿1
00:00:01,000 --> 00:00:03,500
Hola, <i>qué tal</i>

2
00:00:04,000 --> 00:00:06,000
Línea con acentos: àéíòú ç ñ
segunda línea

3
00:00:07,000 --> 00:00:08,000

"""


def test_parse_srt_cleans_tags_and_bom():
    segs = f.parse_srt(SRT)
    assert len(segs) == 2
    assert segs[0].text == "Hola, qué tal"
    assert segs[1].text.endswith("segunda línea")
    assert segs[1].start == 4.0


def test_srt_vtt_roundtrip():
    segs = [Segment(0.5, 2.25, "Primera"), Segment(2.5, 4, "Segunda\nlínea")]
    again = f.parse_srt(f.to_srt(segs))
    assert [(s.start, s.end, s.text) for s in again] == [(0.5, 2.25, "Primera"), (2.5, 4.0, "Segunda\nlínea")]
    vtt = f.to_vtt(segs)
    assert vtt.startswith("WEBVTT")
    assert "00:00:00.500 --> 00:00:02.250" in vtt
    again = f.parse_vtt(vtt)
    assert [s.text for s in again] == ["Primera", "Segunda\nlínea"]


YOUTUBE_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:02.000 align:start position:0%
hello<00:00:00.500><c> world</c>

00:00:02.000 --> 00:00:02.010 align:start position:0%
hello world

00:00:02.010 --> 00:00:04.000 align:start position:0%
hello world
this is<00:00:02.500><c> a test</c>

00:00:04.000 --> 00:00:04.010
this is a test

00:00:04.010 --> 00:00:06.000
this is a test
of rolling captions
"""


def test_vtt_youtube_rolling_dedupe():
    segs = f.parse_vtt(YOUTUBE_VTT)
    assert [s.text for s in segs] == ["hello world", "this is a test", "of rolling captions"]


def test_vtt_with_cue_ids_and_notes():
    vtt = "WEBVTT\n\nNOTE comentario\n\nid-1\n00:01.000 --> 00:02.000\nA\n\n00:02.500 --> 00:03.000 line:0\n<v Ana>B &amp; C\n"
    segs = f.parse_vtt(vtt)
    assert [s.text for s in segs] == ["A", "B & C"]
    assert segs[0].start == 1.0


def test_normalize_fixes_overlaps_and_empties():
    segs = [Segment(2, 5, "b"), Segment(0, 3, "a"), Segment(6, 6, "c"), Segment(7, 8, "  ")]
    out = f.normalize(segs)
    assert [s.text for s in out] == ["a", "b", "c"]
    assert out[0].end <= out[1].start
    assert out[2].end > out[2].start


def test_wrap_text_never_loses_words():
    text = "Esta es una frase bastante larga que necesita repartirse en dos líneas legibles"
    wrapped = f.wrap_text(text, 42, 2)
    lines = wrapped.split("\n")
    assert len(lines) == 2
    assert all(len(ln) <= 42 for ln in lines)
    assert " ".join(lines) == text


def test_resegment_splits_long_segments_and_keeps_time():
    long = Segment(10, 22, "Primera parte de la frase, que es larga. Segunda parte con más contenido todavía; y una tercera parte final.")
    out = f.resegment([long], 42, 2, 7.0)
    assert len(out) >= 2
    assert out[0].start == 10 and out[-1].end == 22
    assert " ".join(s.text for s in out) == long.text
    for a, b in zip(out, out[1:]):
        assert a.end == pytest.approx(b.start)


def test_txt_paragraphs():
    segs = [Segment(0, 1, "Hola."), Segment(1, 2, "Adiós."), Segment(10, 11, "Otra parte.")]
    assert f.to_txt(segs) == "Hola. Adiós.\n\nOtra parte.\n"


def test_load_subtitles_detects_language_from_name(tmp_path: Path):
    p = tmp_path / "Mi vídeo.en.srt"
    p.write_text(SRT, encoding="utf-8")
    doc = f.load_subtitles(p)
    assert doc.language == "en"
    assert len(doc.segments) == 2


def test_load_cp1252_srt(tmp_path: Path):
    p = tmp_path / "antiguo.srt"
    p.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCanción ñ\n".encode("cp1252"))
    assert f.load_subtitles(p).segments[0].text == "Canción ñ"


def test_document_json_roundtrip(tmp_path: Path):
    doc = SubtitleDocument([Segment(0, 1, "a", ["cifras"])], "es", {"engine": "x"})
    p = tmp_path / "d.json"
    doc.save_json(p)
    again = SubtitleDocument.load_json(p)
    assert again.segments[0].flags == ["cifras"]
    assert again.language == "es"
