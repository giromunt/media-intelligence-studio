from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# En Linux sin sesión de audio, el backend PipeWire de Qt falla al crear la salida
# de audio; ALSA funciona sin dispositivo. (En Windows, Qt usa WASAPI.)
if sys.platform.startswith("linux"):
    os.environ.setdefault("QT_AUDIO_BACKEND", "alsa")

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg no disponible")


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MIS_DATA_DIR", str(tmp_path / "data"))
    yield


@pytest.fixture
def settings(tmp_path):
    from mis.core.config import Settings

    s = Settings()
    s.workspace_dir = str(tmp_path / "workspace")
    s.tools_search_root = str(tmp_path / "no-tools")
    return s


# ---------------------------------------------------------------------------
# Medios de prueba generados con FFmpeg (nombre con espacios y acentos)
# ---------------------------------------------------------------------------


def make_video(path: Path, seconds: float = 6.0, with_video: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if with_video:
        args += ["-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}"]
    args += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}"]
    if with_video:
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    args += ["-c:a", "aac" if path.suffix in (".mp4", ".m4a") else "libmp3lame", "-shortest", str(path)]
    subprocess.run(args, check=True)
    return path


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg no disponible")
    d = tmp_path_factory.mktemp("media")
    return make_video(d / "Vídeo de prueba ñ 'comillas'.mp4")


# ---------------------------------------------------------------------------
# Paquete «whisper» falso para ejecutar el worker real sin descargar modelos
# ---------------------------------------------------------------------------

FAKE_WHISPER = textwrap.dedent(
    '''
    import os, time
    _MODELS = {"tiny": "https://example.invalid/tiny.pt", "medium": "https://example.invalid/medium.pt"}
    __version__ = "fake"

    SEGMENTS = [
        (0.0, 2.0, "Hola a todos, bienvenidos."),
        (2.0, 4.0, "Hoy hablamos de 3 temas."),
        (4.0, 5.8, "Gracias por vuestra atención."),
    ]

    class _Model:
        def transcribe(self, audio, language=None, verbose=None, clip_timestamps=None, initial_prompt=None, **kw):
            if os.environ.get("FAKE_WHISPER_LOG"):
                with open(os.environ["FAKE_WHISPER_LOG"], "a", encoding="utf-8") as fh:
                    fh.write((initial_prompt or "") + "\\n")
            start = float(clip_timestamps[0]) if clip_timestamps else 0.0
            if language is None:
                print("Detecting language using up to the first 30 seconds.")
                print("Detected language: Spanish")
            segs = []
            for s, e, t in SEGMENTS:
                if s < start:
                    continue
                if os.environ.get("FAKE_WHISPER_SLOW"):
                    time.sleep(float(os.environ["FAKE_WHISPER_SLOW"]))
                print(f"[00:{s:06.3f} --> 00:{e:06.3f}] {t}")
                segs.append({"start": s, "end": e, "text": " " + t})
            return {"language": language or "es", "segments": segs, "text": ""}

    def load_model(name, device=None, download_root=None):
        if os.environ.get("FAKE_WHISPER_FAIL") == "oom":
            raise MemoryError()
        return _Model()
    '''
)

FAKE_TORCH = "def set_num_threads(n):\n    pass\n__version__ = 'fake'\n"


@pytest.fixture
def fake_whisper(tmp_path, monkeypatch, settings):
    pkg = tmp_path / "fakepkgs"
    (pkg / "whisper").mkdir(parents=True)
    (pkg / "whisper" / "__init__.py").write_text(FAKE_WHISPER, encoding="utf-8")
    (pkg / "torch").mkdir()
    (pkg / "torch" / "__init__.py").write_text(FAKE_TORCH, encoding="utf-8")
    models = tmp_path / "models"
    models.mkdir()
    (models / "medium.pt").write_bytes(b"fake")
    (models / "tiny.pt").write_bytes(b"fake")
    monkeypatch.setenv("PYTHONPATH", str(pkg))
    settings.whisper_python = sys.executable
    settings.whisper_model_dir = str(models)
    settings.whisper_backend = "openai-whisper"
    return models


# ---------------------------------------------------------------------------
# Servidor Ollama simulado en localhost
# ---------------------------------------------------------------------------


class FakeOllama:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.drop_first_item_times = 0  # simula respuestas con líneas de menos
        self.models = ["gemma3:4b"]
        self.typos: dict[str, str] = {}  # texto origen -> traducción con errata
        self.fixes: dict[str, str] = {}  # errata -> corrección que devolverá el modelo
        self.fix_requests: list[dict] = []
        self.capabilities = ["completion", "vision"]
        self.book_requests: list[dict] = []
        self.book_drop_markers = False
        self.book_fail: set[str] = set()
        self.vision_requests: list[dict] = []
        self.analysis_requests: list[dict] = []
        self.vision_answer = {"kind": "slide", "title": "Diapositiva de prueba", "visible_text": "Ventas 2024: 3 temas",
                              "description": "Una diapositiva con un título y una barra.", "data_points": ["3"],
                              "legibility": "good", "relevant": True}

    def _json(self, obj: dict) -> dict:
        return {"message": {"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)}}

    def handle_chat(self, payload: dict) -> dict:
        self.requests.append(payload)
        system = payload["messages"][0]["content"]
        if system.startswith("You are a professional literary translator"):
            self.book_requests.append(payload)
            user = json.loads(payload["messages"][1]["content"])
            target = "CA" if "into Catalan" in system else ("ES" if "into Spanish" in system else "XX")
            items = []
            for it in user["items"]:
                text = it["text"]
                if self.book_drop_markers:
                    import re as _re

                    text = _re.sub(r"⟦[^⟧]*⟧", "", text)
                if text in self.book_fail:
                    continue
                items.append({"id": it["id"], "text": f"[{target}] {text}"})
            return self._json({"translations": items})
        if system.startswith("You analyse a single frame"):
            self.vision_requests.append(payload)
            return self._json(self.vision_answer)
        if system.startswith("You write one section"):
            self.analysis_requests.append(payload)
            user = json.loads(payload["messages"][1]["content"])
            first = user["transcript"].splitlines()[0] if user["transcript"] else "[t=0] "
            t = float(first[3:first.index("]")]) if first.startswith("[t=") else 0
            caps = user.get("captures", [])
            steps = [{"text": "Abrir el menú Archivo", "time": t, "capture": caps[0]["id"] if caps else None}] \
                if "'steps'" in system and "Return an empty" not in system else []
            return self._json({
                "heading": "Bienvenida y temas", "summary": "Se presentan 3 temas y 45 ejemplos.",
                "points": [{"text": "Hoy hablamos de 3 temas.", "type": "cita", "time": t},
                           {"text": "Esto no lo dijo nadie", "type": "cita", "time": t}],
                "steps": steps, "warnings": []})
        if "executive summary" in system:
            self.analysis_requests.append(payload)
            return self._json({"title": "Informe de prueba", "executive_summary": ["El vídeo presenta 3 temas."]})
        target = "ES"
        for code, name in (("CA", "Catalan"), ("EN", "English"), ("ES", "Spanish")):
            if f"into {name}" in system:
                target = code
        user = json.loads(payload["messages"][1]["content"])
        if "non_existent_words" in user:  # corrección ortográfica dirigida
            self.fix_requests.append(user)
            fixed = user["current_translation"]
            for bad, good in self.fixes.items():
                fixed = fixed.replace(bad, good)
            return {"message": {"role": "assistant", "content": json.dumps({"text": fixed}, ensure_ascii=False)}}
        items = [{"id": it["id"], "text": self.typos.get(it["text"], f"[{target}] {it['text']}")} for it in user["items"]]
        if self.drop_first_item_times > 0 and len(items) > 1:
            self.drop_first_item_times -= 1
            items = items[1:]
        return {"message": {"role": "assistant", "content": json.dumps({"translations": items}, ensure_ascii=False)}}


@pytest.fixture
def fake_ollama(settings):
    state = FakeOllama()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/version":
                self._send({"version": "0.0-fake"})
            elif self.path == "/api/tags":
                self._send({"models": [{"name": m} for m in state.models]})
            else:
                self._send({"error": "not found"}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(n))
            if self.path == "/api/show":
                if payload.get("model") not in state.models:
                    self._send({"error": "not found"}, 404)
                else:
                    self._send({"capabilities": state.capabilities})
                return
            if self.path == "/api/chat":
                if payload.get("model") not in state.models:
                    self._send({"error": f"model '{payload.get('model')}' not found"}, 404)
                    return
                self._send(state.handle_chat(payload))
            else:
                self._send({"error": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    settings.ollama_url = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()


# ---------------------------------------------------------------------------
# Diccionario Hunspell mínimo (las pruebas no descargan nada)
# ---------------------------------------------------------------------------

MINI_ES_WORDS = ["lo", "amenazándolo", "están", "estaba", "él", "y", "le", "ha", "prometido", "todo", "hola", "a", "todos"]


@pytest.fixture
def es_dictionary():
    from mis.engines import spelling

    d = spelling.dictionaries_dir()
    (d / "es_ES.aff").write_text("SET UTF-8\nTRY esianrtolcdugmpbhfvyqjzxkwáéíóúñü\n", encoding="utf-8")
    (d / "es_ES.dic").write_text(f"{len(MINI_ES_WORDS)}\n" + "\n".join(MINI_ES_WORDS) + "\n", encoding="utf-8")
    spelling.clear_cache()
    yield d
    spelling.clear_cache()


# ---------------------------------------------------------------------------
# Presentación sintética: diapositivas estáticas, una repetida, otra que se
# construye en dos pasos y un fundido a negro.
# ---------------------------------------------------------------------------

SLIDES = [
    # (color de fondo, cajas [(x, y, w, h, color)], segundos)
    ("0x1E3A5F", [(40, 40, 560, 60, "white"), (40, 140, 300, 30, "0xF2C230")], 5),   # A
    ("0xF4F4F4", [(60, 60, 200, 200, "0xC0392B"), (300, 60, 280, 40, "black")], 5),  # B
    ("0x1E3A5F", [(40, 40, 560, 60, "white"), (40, 140, 300, 30, "0xF2C230")], 4),   # A otra vez
    ("0xFFFFFF", [(40, 40, 560, 50, "0x2E7350")], 3),                                 # C (paso 1)
    ("0xFFFFFF", [(40, 40, 560, 50, "0x2E7350"), (40, 120, 400, 30, "0x5E6876")], 4),  # C (completa)
    ("black", [], 2),                                                                 # negro
]


def make_slideshow(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    inputs, filters = [], []
    for i, (bg, boxes, secs) in enumerate(SLIDES):
        inputs += ["-f", "lavfi", "-i", f"color=c={bg}:s=640x360:r=25:d={secs}"]
        chain = f"[{i}:v]" + ("," .join(f"drawbox=x={x}:y={y}:w={w}:h={h}:color={c}:t=fill" for x, y, w, h, c in boxes) or "null")
        filters.append(chain + f"[v{i}]")
    total = sum(s for *_r, s in SLIDES)
    concat = "".join(f"[v{i}]" for i in range(len(SLIDES))) + f"concat=n={len(SLIDES)}:v=1:a=0[v]"
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs,
            "-f", "lavfi", "-i", f"sine=frequency=300:sample_rate=44100:duration={total}",
            "-filter_complex", ";".join(filters + [concat]), "-map", "[v]", "-map", f"{len(SLIDES)}:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    subprocess.run(args, check=True)
    return path


@pytest.fixture(scope="session")
def slideshow(tmp_path_factory):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg no disponible")
    return make_slideshow(tmp_path_factory.mktemp("slides") / "Presentación de prueba.mp4")


# ---------------------------------------------------------------------------
# Libro EPUB sintético (EPUB 3 con NCX, estilos, imagen y formato en línea)
# ---------------------------------------------------------------------------

EPUB_CH1 = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head><title>Chapter One</title><link rel="stylesheet" href="style.css" type="text/css"/></head>
<body>
<h1 class="chap" id="c1">Chapter One</h1>
<p class="first">It was a <i>very</i> cold morning&nbsp;in <a href="ch2.xhtml#x">London</a>.</p>
<p>She opened the door.<br/>Nobody was there.</p>
<div class="box">Loose text here<p>Inner paragraph with <b>bold <i>nested</i></b> words.</p></div>
<ul><li>First item</li><li>Second item</li></ul>
<table><tr><th>Year</th><td>1984</td></tr></table>
<p><img src="img.png" alt="map"/></p>
<pre>print("do not translate")</pre>
<p translate="no">Keep me</p>
</body></html>"""

EPUB_OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="id">urn:uuid:1234</dc:identifier><dc:title>The Cold Morning</dc:title>
<dc:language>en-GB</dc:language><dc:creator>A. Writer</dc:creator></metadata>
<manifest>
<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
<item id="css" href="style.css" media-type="text/css"/>
<item id="img" href="img.png" media-type="image/png" properties="cover-image"/>
</manifest><spine toc="ncx"><itemref idref="ch1"/></spine></package>"""

EPUB_NAV = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Contents</title></head>
<body><nav epub:type="toc"><h2>Contents</h2><ol><li><a href="ch1.xhtml#c1">Chapter One</a></li></ol></nav></body></html>"""

EPUB_NCX = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><docTitle><text>The Cold Morning</text></docTitle>
<navMap><navPoint id="n1" playOrder="1"><navLabel><text>Chapter One</text></navLabel><content src="ch1.xhtml#c1"/></navPoint></navMap></ncx>"""


def make_epub(path: Path, extra: dict | None = None) -> Path:
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                   "</rootfiles></container>", zipfile.ZIP_DEFLATED)
        for name, data in (("content.opf", EPUB_OPF), ("ch1.xhtml", EPUB_CH1), ("nav.xhtml", EPUB_NAV),
                           ("toc.ncx", EPUB_NCX), ("style.css", "p.first{text-indent:0}"),
                           ("img.png", b"\\x89PNG fake")):
            z.writestr("OEBPS/" + name, data, zipfile.ZIP_DEFLATED)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return path


@pytest.fixture
def sample_epub(tmp_path):
    return make_epub(tmp_path / "libros" / "The Cold Morning – edición ñ.epub")
