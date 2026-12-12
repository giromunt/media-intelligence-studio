# -*- mode: python ; coding: utf-8 -*-
"""Empaquetado con PyInstaller (carpeta, no un único .exe: arranca mucho más rápido).

    pyinstaller packaging/mis.spec --noconfirm --clean

Genera dist/MediaIntelligenceStudio/ con:
  MediaIntelligenceStudio.exe  la aplicación (sin consola)
  mis-worker.exe               procesos auxiliares (faster-whisper, hablantes, yt-dlp, línea de órdenes)
  _internal/                   Python, Qt, modelos de librería, diccionarios, deno, scripts de los workers

Whisper «normal» (openai-whisper) no se incluye: se sigue usando el de D:\\Whisper\\.venv.
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"
WIN = sys.platform == "win32"
ICON = str(SRC / "mis" / "ui" / "assets" / "app.ico") if WIN else None

datas = [
    (str(SRC / "mis" / "ui" / "assets"), "mis/ui/assets"),
    (str(SRC / "mis" / "engines" / "worker"), "mis/engines/worker"),
    (str(SRC / "mis" / "locales"), "mis/locales"),  # traducciones de la interfaz
]
dicts = ROOT / "build" / "data" / "dictionaries"  # los descarga el paso de compilación
if dicts.is_dir():
    datas.append((str(dicts), "dictionaries"))
yamnet = ROOT / "build" / "data" / "yamnet"  # detector de risas (lo convierte la CI)
if (yamnet / "yamnet.onnx").is_file():
    datas.append((str(yamnet), "mis/assets/yamnet"))
datas += collect_data_files("faster_whisper")  # modelo VAD (silero) en assets
datas += collect_data_files("yt_dlp")
datas += collect_data_files("certifi")

binaries = []
for pkg in ("ctranslate2", "sherpa_onnx", "onnxruntime", "av", "sentencepiece"):
    try:
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass
import deno  # noqa: E402

binaries.append((deno.find_deno_bin(), "deno"))

def _script_imports(folder: Path) -> list[str]:
    """Los scripts de los workers se ejecutan desde archivo (runpy): PyInstaller no ve sus imports."""
    import ast

    names = set()
    for f in folder.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names.add(node.module)
    return sorted(n for n in names if n.split(".")[0] not in ("whisper", "torch"))  # openai-whisper: externo


hidden = (
    _script_imports(SRC / "mis" / "engines" / "worker") +
    collect_submodules("yt_dlp")
    + collect_submodules("faster_whisper")
    + collect_submodules("sherpa_onnx")
    + collect_submodules("keyring")
    + ["ctranslate2", "sentencepiece", "mis.engines.nmt", "mis.engines.epub", "mis.engines.booktrans", "lxml.etree", "yaml", "ctranslate2.converters", "ctranslate2.converters.opus_mt", "ctranslate2.converters.marian", "truststore", "certifi", "lxml._elementpath", "av", "tokenizers", "huggingface_hub", "onnxruntime", "numpy", "docx",
       "spylls.hunspell", "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtNetwork", "mis.app", "mis.cli", "mis.ui.podcasts_page", "mis.podcasts.queue", "sqlite3",
       "mis.worker_entry"]
)
excludes = ["torch", "tensorflow", "matplotlib", "tkinter", "IPython", "pytest", "PyQt5", "PyQt6", "pandas", "scipy",
            "sympy", "notebook"]

common = dict(pathex=[str(SRC)], binaries=binaries, datas=datas, hiddenimports=hidden, excludes=excludes,
              noarchive=False)
a_app = Analysis([str(ROOT / "packaging" / "launch_app.py")], **common)
a_wrk = Analysis([str(ROOT / "packaging" / "launch_worker.py")], **common)

pyz_app = PYZ(a_app.pure)
pyz_wrk = PYZ(a_wrk.pure)

exe_app = EXE(pyz_app, a_app.scripts, [], exclude_binaries=True, name="MediaIntelligenceStudio",
              console=False, icon=ICON, upx=False)
exe_wrk = EXE(pyz_wrk, a_wrk.scripts, [], exclude_binaries=True, name="mis-worker",
              console=True, icon=ICON, upx=False)

coll = COLLECT(exe_app, exe_wrk,
               a_app.binaries, a_app.datas, a_wrk.binaries, a_wrk.datas,
               name="MediaIntelligenceStudio", upx=False)
