"""v0.6: traductor especializado (Aina) para el catalán."""

from __future__ import annotations

import hashlib
import io
import json

import pytest

from conftest import needs_ffmpeg
from mis.engines import nmt
from mis.subtitles.model import Segment, SubtitleDocument
from test_v04 import BASE, run

SEGS = [
    Segment(0.0, 3.0, "What is the fourth commandment?"),
    Segment(3.0, 7.0, "Keep the Sabbath part of keeping the"),
    Segment(7.0, 10.5, "Sabbath holy is not working on the"),
    Segment(10.5, 12.0, "Sabbath."),
    Segment(15.0, 17.0, "And we have 3 bills today, okay"),
]


class FakeSP:
    def encode(self, text, out_type=str):
        return text.split()

    def decode(self, pieces):
        return " ".join(pieces)


class FakeTranslator:
    """«Traduce» poniendo las palabras en mayúsculas (y deja intactas las que ya lo están)."""

    def __init__(self):
        self.batches = []
        self.drop = set()  # palabras que el «traductor» se come

    def translate_batch(self, batch, **kw):
        from types import SimpleNamespace as NS

        self.batches.append([" ".join(t) for t in batch])
        return [NS(hypotheses=[[w.upper() for w in toks if w.lower() not in self.drop]]) for toks in batch]


@pytest.fixture
def fake_aina(monkeypatch):
    tr = FakeTranslator()
    monkeypatch.setattr(nmt, "_load", lambda m, threads=0: (tr, FakeSP()))
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    monkeypatch.setattr(nmt, "package_available", lambda: True)
    return tr


def test_sentence_groups_join_cut_subtitles():
    assert nmt.sentence_groups(SEGS) == [[0], [1, 2, 3], [4]]
    # una pausa larga también corta la frase
    segs = [Segment(0, 1, "and then"), Segment(5, 6, "we left")]
    assert nmt.sentence_groups(segs) == [[0], [1]]


def test_split_proportional_keeps_every_word():
    text = "Guardar el dissabte, part de santificar el dissabte, és no treballar el dissabte."
    parts = nmt.split_proportional(text, [22, 48, 8])
    assert len(parts) == 3 and " ".join(parts) == text
    assert parts[0].endswith(",")  # corta en una pausa cercana
    assert all(parts)
    assert nmt.split_proportional("Hola", [5, 5]) == ["Hola", ""]


def test_nmt_translate_document(fake_aina, settings):
    from mis.engines.translator import TranslationConfig

    m = nmt.find("en", "ca")
    cfg = TranslationConfig(model="", source_lang="en", target_lang="ca", glossary=[("bills", "projectes de llei")],
                            spellcheck=False)
    out = nmt.NMTTranslator(settings, m).translate(SubtitleDocument(SEGS, "en"), cfg)
    assert len(out.segments) == len(SEGS)
    assert [s.start for s in out.segments] == [s.start for s in SEGS]
    assert fake_aina.batches[0][1] == "Keep the Sabbath part of keeping the Sabbath holy is not working on the Sabbath."
    joined = " ".join(out.segments[i].text for i in (1, 2, 3))
    assert joined == "KEEP THE SABBATH PART OF KEEPING THE SABBATH HOLY IS NOT WORKING ON THE SABBATH."
    assert all(out.segments[i].text for i in (1, 2, 3))
    # Glosario: el término se sustituye antes de traducir y el traductor lo conserva
    assert "projectes de llei" in fake_aina.batches[0][2]
    assert not any(f.startswith("glosario") for f in out.segments[4].flags)
    # Si el traductor lo pierde, el segmento queda marcado para revisar
    fake_aina.drop = {"llei"}
    out = nmt.NMTTranslator(settings, m).translate(SubtitleDocument(SEGS, "en"), cfg)
    assert any(f.startswith("glosario") for f in out.segments[4].flags)
    assert out.meta["engine"] == "nmt" and out.meta["model"] == m.repo


def test_choose_engine(settings, monkeypatch):
    monkeypatch.setattr(nmt, "package_available", lambda: True)
    monkeypatch.setattr(nmt, "model_ready", lambda m: False)
    assert nmt.choose(settings, "en", "ca") == ("ollama", None)  # automático sin modelo
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    assert nmt.choose(settings, "en", "ca")[0] == "nmt"
    assert nmt.choose(settings, "en", "fr") == ("ollama", None)  # sin traductor especializado
    assert nmt.choose(settings, "ja", "ca") == ("ollama", None)
    settings.translation_engines = {"ca": "ollama"}
    assert nmt.choose(settings, "en", "ca") == ("ollama", None)


@needs_ffmpeg
def test_pipeline_uses_aina_for_catalan_only(settings, sample_video, fake_whisper, fake_ollama, fake_aina):
    opts = {**BASE, "target_languages": ["ca", "en"], "formats": ["srt"], "source_language": "es"}
    ok, job = run(settings, sample_video, **opts)
    assert ok, job.error
    from mis.jobs import documents as docs

    ca = docs.load_translation(job, "ca")
    en = docs.load_translation(job, "en")
    assert ca.meta["engine"] == "nmt" and ca.segments[0].text == "HOLA A TODOS, BIENVENIDOS."
    assert en.segments[0].text.startswith("[EN]")  # Gemma (Ollama simulado)
    sys_prompts = [r["messages"][0]["content"] for r in fake_ollama.requests]
    assert not any("into Catalan" in p for p in sys_prompts)
    assert job.engines["translation"]["by_language"]["ca"].startswith("Aina")
    # Cambiar a Gemma para el catalán: se vuelve a traducir solo el catalán
    n = len(fake_aina.batches)
    settings.translation_engines = {"ca": "ollama"}
    ok, job = run(settings, None, job=job)
    assert ok and len(fake_aina.batches) == n
    assert docs.load_translation(job, "ca").segments[0].text.startswith("[CA]")


def test_download_verifies_and_pins_revision(monkeypatch):
    model_bin, cfg, spm_, vocab = b"pesos", b"{}", b"spm", b"[]"
    api = {"sha": "abc123", "siblings": [
        {"rfilename": "model.bin", "lfs": {"sha256": hashlib.sha256(model_bin).hexdigest(), "size": 5}},
        {"rfilename": "config.json", "size": 2}, {"rfilename": "spm.model", "lfs": {
            "sha256": hashlib.sha256(spm_).hexdigest(), "size": 3}},
        {"rfilename": "shared_vocabulary.json", "size": 2},
        {"rfilename": "en-ca.params", "lfs": {"sha256": "x", "size": 999}}, {"rfilename": "README.md"}]}
    bodies = {"model.bin": model_bin, "config.json": cfg, "spm.model": spm_, "shared_vocabulary.json": vocab}
    urls = []

    class R(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=0, **kw):
        urls.append(req.full_url)
        if "/api/models/" in req.full_url:
            return R(json.dumps(api).encode())
        return R(bodies[req.full_url.rsplit("/", 1)[1]])

    from mis.core import download as dl

    monkeypatch.setattr(nmt.urllib.request, "urlopen", fake)
    monkeypatch.setattr(dl.urllib.request, "urlopen", fake)
    m = nmt.find("en", "ca")
    d = nmt.download_model(m)
    assert nmt.model_ready(m) and (d / "model.bin").read_bytes() == model_bin
    assert nmt.info(m)["revision"] == "abc123"
    assert all("/resolve/abc123/" in u for u in urls if "/resolve/" in u)
    assert not any(u.endswith(".params") for u in urls)
    # Un archivo alterado no se acepta
    import shutil

    shutil.rmtree(d)
    bodies["model.bin"] = b"otro"
    with pytest.raises(Exception, match="no coincide"):
        nmt.download_model(m)
    assert not nmt.model_ready(m)


def test_alternative_engine(settings, monkeypatch):
    from mis.ui.compare_dialog import alternative

    monkeypatch.setattr(nmt, "model_ready", lambda m: False)
    name, why = alternative(settings, "en", "ca", "ollama")
    assert name is None and "Ajustes › Traducción" in why
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    assert alternative(settings, "en", "ca", "ollama")[0].startswith("Aina")
    assert "Ollama" in alternative(settings, "en", "ca", "nmt")[0]
    assert alternative(settings, "en", "fr", "ollama")[0] is None


def test_compare_dialog_lets_you_pick(qtbot, settings, fake_aina):
    from PySide6.QtCore import Qt

    from mis.ui.compare_dialog import CompareDialog

    m = nmt.find("en", "ca")
    segs = SEGS[:2]
    dlg = CompareDialog(settings, "en", "ca", m.label, lambda: nmt.NMTTranslator(settings, m), [4, 7], segs,
                        ["Quin és el quart manament?", "Gemma"], 0.0)
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg.buttons.button(dlg.buttons.StandardButton.Ok).isEnabled(), timeout=5000)
    assert dlg.table.item(0, 3).text() == "WHAT IS THE FOURTH COMMANDMENT?"
    dlg.table.item(1, 3).setCheckState(Qt.CheckState.Checked)
    dlg._accept()
    assert dlg.chosen == {7: "KEEP THE SABBATH PART OF KEEPING THE"}
