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
