"""v0.8: idioma de la interfaz (castellano, catalán, inglés)."""

from __future__ import annotations

import ast
import json
import string
from pathlib import Path

import pytest

from mis import i18n

SRC = Path(__file__).resolve().parents[1] / "src" / "mis"


@pytest.fixture(autouse=True)
def _spanish_after():
    yield
    i18n.set_language("es")


def _keys() -> set[str]:
    keys = set()
    for p in SRC.rglob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "tr" and n.args
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                keys.add(n.args[0].value)
    return keys


def _fields(s: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(s) if f is not None}


@pytest.mark.parametrize("lang", ["en", "ca"])
def test_catalog_covers_interface_and_keeps_placeholders(lang):
    catalog = json.loads((SRC / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
    missing = sorted(k for k in _keys() if k not in catalog)
    assert not missing, missing[:20]
    for es, t in catalog.items():
        assert _fields(t) <= _fields(es), (es, t)


def test_tr_switches_language_and_formats():
    i18n.set_language("en")
    assert i18n.tr("Abrir carpeta") == "Open folder"
    assert i18n.tr("Analizando con {model}", model="gemma3") == "Analysing with gemma3"
    assert i18n.tr("Texto que no existe {x}", x=1) == "Texto que no existe 1"
    i18n.set_language("ca")
    assert i18n.tr("Abrir carpeta") == "Obre la carpeta"
    i18n.set_language("xx")
    assert i18n.language() == "es" and i18n.tr("Abrir carpeta") == "Abrir carpeta"


def test_language_comes_from_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("MIS_LANG", raising=False)
    monkeypatch.setenv("MIS_DATA_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text('{"ui_language": "ca"}', encoding="utf-8")
    assert i18n.set_language(None) == "ca"
    import os
    assert os.environ["MIS_LANG"] == "ca"  # los procesos auxiliares lo heredan


def test_settings_dialog_has_language_choice(qtbot, settings):
    from mis.ui.settings_dialog import SettingsDialog

    dlg = SettingsDialog(settings)
    qtbot.addWidget(dlg)
    assert [dlg.ui_language.itemData(i) for i in range(dlg.ui_language.count())] == ["es", "ca", "en"]
    dlg.ui_language.setCurrentIndex(dlg.ui_language.findData("en"))
    dlg._save()
    assert dlg.settings.ui_language == "en"


def test_app_language_follows_settings_not_inherited_env(tmp_path, monkeypatch):
    """Al reiniciar tras cambiar de idioma, la copia nueva hereda MIS_LANG del proceso anterior."""
    monkeypatch.setenv("MIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MIS_LANG", "es")
    (tmp_path / "settings.json").write_text('{"ui_language": "en"}', encoding="utf-8")
    assert i18n.set_language(i18n.settings_language()) == "en"
    assert i18n.tr("Abrir carpeta") == "Open folder"


# ---------------------------------------------------------------------------
# Sincronía de subtítulos: tiempos por palabra
# ---------------------------------------------------------------------------

def _w(*items):
    return [(a, b, t) for a, b, t in items]


def test_segment_starts_at_first_word_not_previous_end():
    from mis.engines.worker.whisper_worker import _segment_dicts

    # Whisper da 4,75–5,83 al segmento, pero la frase suena de 4,20 a 5,10
    out = _segment_dicts(4.75, 5.83, "Siempre lo negó.", _w((4.2, 4.5, " Siempre"), (4.5, 4.7, " lo"), (4.7, 5.1, " negó.")))
    assert out == [{"start": 4.2, "end": 5.1, "text": "Siempre lo negó."}]


def test_long_segment_split_at_punctuation_with_real_word_times():
    from mis.engines.worker.whisper_worker import split_by_words

    words = []
    t = 10.0
    text = ("La unidad central operativa de la Guardia Civil ha llegado a la conclusión, "
            "de que Sánchez ha tenido un papel relevante y directo en estas actuaciones.")
    for wd in text.split():
        words.append((t, t + 0.3, " " + wd))
        t += 0.35 if not wd.endswith(",") else 1.0  # pausa larga tras la coma
    out = split_by_words(words, max_chars=84)
    assert len(out) == 2
    assert out[0]["text"].endswith("conclusión,") and out[1]["text"].startswith("de que")
    i = next(k for k, w in enumerate(words) if w[2].strip() == "conclusión,")
    first_after = words[i + 1]
    assert out[1]["start"] == round(first_after[0], 3)  # tiempo real de la palabra, no reparto por caracteres
    assert " ".join(o["text"] for o in out) == text


def test_words_that_do_not_match_text_fall_back_to_segment_times():
    from mis.engines.worker.whisper_worker import _segment_dicts

    out = _segment_dicts(1.0, 2.0, "Hola a todos.", _w((1.1, 1.4, " Adiós")))
    assert out == [{"start": 1.0, "end": 2.0, "text": "Hola a todos."}]
    assert _segment_dicts(1.0, 2.0, "Hola.", []) == [{"start": 1.0, "end": 2.0, "text": "Hola."}]


def test_long_segment_without_punctuation_respects_max_seconds():
    from mis.engines.worker.whisper_worker import split_by_words

    words = [(i * 0.5, i * 0.5 + 0.4, " palabra") for i in range(30)]  # 15 s, sin signos
    out = split_by_words(words, max_chars=400, max_seconds=7.0)
    assert len(out) >= 3 and all(o["end"] - o["start"] <= 7.0 for o in out)
