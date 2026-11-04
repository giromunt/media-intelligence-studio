from pathlib import Path

import pytest

from mis.engines import spelling
from mis.engines.translator import FLAG_SPELLING, TranslationConfig, Translator
from mis.subtitles.model import Segment, SubtitleDocument


def test_check_detects_invented_word(es_dictionary):
    issues = spelling.check("Estaba amenándolo y todo", "es", source_text="He was threatening him")
    assert [i.word for i in issues] == ["amenándolo"]
    assert "amenazándolo" in issues[0].suggestions


def test_check_skips_names_acronyms_and_glossary(es_dictionary):
    assert spelling.check("Hola Trump y NIIF", "es", source_text="Hello Trump") == []
    assert spelling.check("Hola BDO", "es", protected=["BDO"]) == []


def test_no_dictionary_returns_none():
    assert spelling.check("cualquier cosa", "es") is None


def test_translation_fixes_typo_with_targeted_request(es_dictionary, fake_ollama, settings):
    fake_ollama.typos = {"He was threatening him": "Estaba amenándolo"}
    fake_ollama.fixes = {"amenándolo": "amenazándolo"}
    doc = SubtitleDocument([Segment(0, 2, "He was threatening him"), Segment(2, 3, "Hello all")], "en")
    t = Translator(settings)
    out = t.translate(doc, TranslationConfig("gemma3:4b", "en", "es"))
    assert out.segments[0].text == "Estaba amenazándolo"
    assert not any(f.startswith(FLAG_SPELLING) for f in out.segments[0].flags)
    assert len(fake_ollama.fix_requests) == 1
    assert fake_ollama.fix_requests[0]["non_existent_words"] == ["amenándolo"]
    assert out.meta["spelling_fixed"] == 1


def test_uncorrectable_typo_is_flagged_with_suggestion(es_dictionary, fake_ollama, settings):
    fake_ollama.typos = {"He was threatening him": "Estaba amenándolo"}  # el modelo no lo corrige
    doc = SubtitleDocument([Segment(0, 2, "He was threatening him")], "en")
    out = Translator(settings).translate(doc, TranslationConfig("gemma3:4b", "en", "es"))
    assert out.segments[0].text == "Estaba amenándolo"
    assert "ortografía: amenándolo → amenazándolo" in out.segments[0].flags


def test_spellcheck_can_be_disabled(es_dictionary, fake_ollama, settings):
    fake_ollama.typos = {"He was threatening him": "Estaba amenándolo"}
    doc = SubtitleDocument([Segment(0, 2, "He was threatening him")], "en")
    out = Translator(settings).translate(doc, TranslationConfig("gemma3:4b", "en", "es", spellcheck=False))
    assert out.segments[0].flags == [] and not fake_ollama.fix_requests


def test_settings_migration_lowers_temperature(tmp_path):
    from mis.core.config import load_settings

    p = tmp_path / "s.json"
    p.write_text('{"translation_temperature": 0.2}', encoding="utf-8")
    assert load_settings(p).translation_temperature == 0.1
    p.write_text('{"translation_temperature": 0.2, "settings_version": 2}', encoding="utf-8")
    assert load_settings(p).translation_temperature == 0.2


REAL = Path("/tmp/claude-0/dicts")


@pytest.mark.skipif(not (REAL / "es_ES.dic").exists(), reason="diccionario real de LibreOffice no descargado")
def test_real_libreoffice_dictionaries(tmp_path):
    """Con los diccionarios reales: la errata del caso real y una frase correcta."""
    for f in ("es_ES", "ca"):
        for ext in (".dic", ".aff"):
            (tmp_path / f"{f}{ext}").write_bytes((REAL / f"{f}{ext}").read_bytes())
    spelling.clear_cache()
    bad = spelling.check("Nick Fuentes repasa cada promesa, amenándolo con datos.", "es", "Nick Fuentes", directory=tmp_path)
    assert [i.word for i in bad] == ["amenándolo"]
    ok = spelling.check("Los republicanos prometieron bajar los impuestos y no lo cumplieron.", "es", directory=tmp_path)
    assert ok == []
    assert spelling.check("L'auditoria s'ha d'entregar demà, amenaçant-lo.", "ca", directory=tmp_path) == []
    spelling.clear_cache()
