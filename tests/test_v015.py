"""v0.13: TranslateGemma y SalamandraTA como motores opcionales para el catalán, y comparar varios motores."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import needs_ffmpeg
from mis.engines import llmtrans, nmt
from mis.engines.translator import TranslationConfig
from mis.subtitles.model import SubtitleDocument
from test_v04 import BASE, run
from test_v06 import SEGS, fake_aina  # noqa: F401  (fixture)


class FakeSentenceOllama:
    """Ollama simulado para los traductores de frase: devuelve el texto en mayúsculas con un prefijo."""

    def __init__(self):
        self.models = {"translategemma:4b": "sha256:tg4", "salamandrata-7b-v3:q4_k_m": "sha256:sal",
                       "gemma3:4b": "sha256:g3"}
        self.chats: list[dict] = []
        self.unloaded: list[str] = []
        self.pulled: list[str] = []
        self.created: list[dict] = []
        self.blobs: dict[str, int] = {}
        self.vram = 0

    def answer(self, payload: dict) -> str:
        prompt = payload["messages"][-1]["content"]
        if payload["model"].startswith("translategemma"):
            text = prompt.split("\n\n\n", 1)[1]
            return "TG " + text.upper()
        if "Source Text: " in prompt:
            text = prompt.split("Source Text: ", 1)[1]
            terms = [line[2:].split(" -> ") for line in prompt.splitlines() if line.startswith("- ")]
            out = text.upper()
            for a, b in terms:
                out = out.replace(a.upper(), b)
            return "SAL " + out
        text = prompt.split("English: ", 1)[1].rsplit(" \nCatalan:", 1)[0]
        return "SAL " + text.upper()


@pytest.fixture
def sentence_ollama(settings):
    state = FakeSentenceOllama()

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

        def _stream(self, events):
            body = b"".join(json.dumps(e).encode() + b"\n" for e in events)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            code = 200 if self.path.split("/")[-1] in state.blobs else 404
            self.send_response(code)
            self.end_headers()

        def do_GET(self):
            if self.path == "/api/version":
                self._send({"version": "0.40.0-fake"})
            elif self.path == "/api/tags":
                self._send({"models": [{"name": m, "model": m, "digest": d} for m, d in state.models.items()]})
            elif self.path == "/api/ps":
                self._send({"models": [{"name": m, "size": 100, "size_vram": state.vram} for m in state.models]})
            else:
                self._send({"error": "not found"}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(n)
            if self.path.startswith("/api/blobs/"):
                state.blobs[self.path.split("/")[-1]] = len(raw)
                self._send({}, 201)
                return
            payload = json.loads(raw or b"{}")
            if self.path == "/api/chat":
                if payload.get("model") not in state.models:
                    self._send({"error": f"model '{payload.get('model')}' not found"}, 404)
                    return
                state.chats.append(payload)
                self._send({"message": {"role": "assistant", "content": state.answer(payload)}})
            elif self.path == "/api/generate":
                if payload.get("keep_alive") == 0:
                    state.unloaded.append(payload["model"])
                self._send({"done": True})
            elif self.path == "/api/pull":
                state.pulled.append(payload["model"])
                state.models[payload["model"]] = "sha256:new"
                self._stream([{"status": "pulling", "total": 1000, "completed": 500},
                              {"status": "pulling", "total": 1000, "completed": 1000}, {"status": "success"}])
            elif self.path == "/api/create":
                state.created.append(payload)
                state.models[payload["model"]] = "sha256:created"
                self._stream([{"status": "creating"}, {"status": "success"}])
            else:
                self._send({"error": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings.ollama_url = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()


def _cfg(glossary=None):
    return TranslationConfig(model="", source_lang="en", target_lang="ca", glossary=list(glossary or []),
                             spellcheck=False)


# --- formatos de petición (copiados de las fichas) ------------------------------

def test_translategemma_prompt_follows_model_card():
    p = llmtrans.translategemma_prompt("Hi there.", "en", "ca")
    assert p.startswith("You are a professional English (en) to Catalan (ca) translator. Your goal is to "
                        "accurately convey the meaning and nuances of the original English text while adhering "
                        "to Catalan grammar, vocabulary, and cultural sensitivities.\n")
    assert "Produce only the Catalan translation, without any additional explanations or commentary. Please " \
           "translate the following English text into Catalan:\n\n\nHi there." in p
    assert p.count("\n") == 4  # un salto tras la primera línea y dos líneas en blanco antes del texto


def test_salamandra_prompts_follow_model_card():
    assert llmtrans.salamandra_prompt("Hi.", "en", "ca") == \
        "Translate the following text from English into Catalan.\nEnglish: Hi. \nCatalan:"
    p = llmtrans.salamandra_prompt("The bills.", "en", "ca", [("bills", "projectes de llei")])
    assert p.startswith("Please translate the following English text to Catalan while respecting the glossary entries.")
    assert "Required Terminology:\n\n- bills -> projectes de llei\n\nSource Text: The bills." in p


# --- traductores ------------------------------------------------------------------

def test_translategemma_gets_the_same_sentences_as_aina(settings, sentence_ollama, fake_aina):  # noqa: F811
    m = llmtrans.TGEMMA_4B
    tr = llmtrans.LLMSentenceTranslator(settings, m)
    tr.check_ready()
    out = tr.translate(SubtitleDocument(SEGS, "en"), _cfg([("bills", "projectes de llei")]))
    chats = sentence_ollama.chats
    assert len(chats) == 1 + len(nmt.sentence_groups(SEGS))  # carga + una petición por frase
    assert all(c["options"]["temperature"] == 0 and len(c["messages"]) == 1 and "format" not in c for c in chats)
    sent = [c["messages"][0]["content"].split("\n\n\n", 1)[1] for c in chats[1:]]
    aina_in = nmt.NMTTranslator(settings, nmt.find("en", "ca"))
    aina_in.translate(SubtitleDocument(SEGS, "en"), _cfg([("bills", "projectes de llei")]))
    assert sent == fake_aina.batches[-1]  # exactamente lo mismo que recibe Aina (glosario ya sustituido)
    assert out.segments[1].text.startswith("TG KEEP")
    assert [s.text for s in out.segments[1:4]] == nmt.split_proportional(
        "TG KEEP THE SABBATH PART OF KEEPING THE SABBATH HOLY IS NOT WORKING ON THE SABBATH.", [36, 34, 8])
    assert out.meta["engine"] == "translategemma" and out.meta["model"] == "translategemma:4b"
    assert out.meta["digest"] == "sha256:tg4"
    assert tr.stats["processor"] == "CPU" and tr.stats["secs"] >= 0
    tr.unload()
    assert sentence_ollama.unloaded == ["translategemma:4b"]


def test_salamandra_uses_its_terminology_template(settings, sentence_ollama):
    tr = llmtrans.LLMSentenceTranslator(settings, llmtrans.SALAMANDRA)
    out = tr.translate(SubtitleDocument(SEGS, "en"), _cfg([("bills", "projectes de llei")]))
    prompts = [c["messages"][0]["content"] for c in sentence_ollama.chats[1:]]
    with_terms = [p for p in prompts if "Required Terminology" in p]
    assert len(with_terms) == 1 and "- bills -> projectes de llei" in with_terms[0]
    assert "bills" in with_terms[0].split("Source Text: ")[1]  # el original no se toca
    assert out.segments[4].text == "SAL AND WE HAVE 3 projectes de llei TODAY, OKAY"
    assert not out.segments[4].flags  # el término está: no se marca
    assert out.meta["engine"] == "salamandrata" and out.meta["digest"] == "sha256:sal"


def test_missing_model_is_explained(settings, sentence_ollama):
    del sentence_ollama.models["translategemma:4b"]
    from mis.core.errors import DependencyError

    with pytest.raises(DependencyError, match="TranslateGemma 4B"):
        llmtrans.LLMSentenceTranslator(settings, llmtrans.TGEMMA_4B).check_ready()


def test_gpu_is_reported(settings, sentence_ollama):
    sentence_ollama.vram = 100
    assert llmtrans.Ollama(settings.ollama_url).processor("translategemma:4b") == "GPU"
    sentence_ollama.vram = 40
    assert llmtrans.Ollama(settings.ollama_url).processor("translategemma:4b") == "CPU/GPU"


def test_12b_only_with_more_than_16_gb(settings):
    assert llmtrans.tgemma_choices(15.6) == [llmtrans.TGEMMA_4B]
    assert llmtrans.tgemma_choices(16.0) == [llmtrans.TGEMMA_4B]
    assert llmtrans.tgemma_choices(31.3) == [llmtrans.TGEMMA_4B, llmtrans.TGEMMA_12B]
    assert llmtrans.total_ram_gb() > 0  # se mide en el equipo


def test_downloads_go_through_ollama_api(settings, sentence_ollama, monkeypatch, tmp_path):
    steps = []
    llmtrans.download_model(settings, llmtrans.TGEMMA_12B, progress=lambda f, t: steps.append((f, t)))
    assert sentence_ollama.pulled == ["translategemma:12b"] and any(f == 1.0 for f, _t in steps)
    # SalamandraTA: el GGUF oficial (verificado) y luego a Ollama con la plantilla ChatML
    gguf = tmp_path / llmtrans.SALAMANDRA_FILE
    monkeypatch.setattr(llmtrans, "gguf_dir", lambda: tmp_path)

    def fake_download(url, dest, sha256=None, **kw):
        assert url == llmtrans.SALAMANDRA_URL and sha256 == llmtrans.SALAMANDRA_SHA256
        dest.write_bytes(b"GGUF" * 10)
        return dest

    monkeypatch.setattr("mis.core.download.download", fake_download)
    del sentence_ollama.models[llmtrans.SALAMANDRA_TAG]
    llmtrans.download_model(settings, llmtrans.SALAMANDRA)
    created = sentence_ollama.created[-1]
    assert created["model"] == llmtrans.SALAMANDRA_TAG and created["template"] == llmtrans.CHATML
    assert created["files"] == {llmtrans.SALAMANDRA_FILE: f"sha256:{llmtrans.SALAMANDRA_SHA256}"}
    assert created["parameters"]["stop"] == ["<|im_end|>"]
    assert sentence_ollama.blobs[f"sha256:{llmtrans.SALAMANDRA_SHA256}"] == 40
    assert not gguf.exists()  # no ocupa el disco dos veces


def test_pull_can_be_cancelled(settings, sentence_ollama):
    from mis.core.cancel import CancelToken
    from mis.core.errors import CancelledError

    tok = CancelToken()
    tok.cancel()
    with pytest.raises(CancelledError):
        llmtrans.Ollama(settings.ollama_url).pull("translategemma:4b", tok)


# --- elección del motor -------------------------------------------------------------

def test_choose_new_engines_only_for_subtitles(settings, monkeypatch):
    monkeypatch.setattr(nmt, "package_available", lambda: True)
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    assert nmt.choose(settings, "en", "ca")[0] == "nmt"  # «Automático» sigue con Aina
    settings.translation_engines = {"ca": "translategemma"}
    assert nmt.choose(settings, "en", "ca") == ("translategemma", llmtrans.TGEMMA_4B)
    settings.translation_engines = {"ca": "salamandrata"}
    assert nmt.choose(settings, "en", "ca") == ("salamandrata", llmtrans.SALAMANDRA)
    # los libros siguen con Aina (o Gemma si no está), sin fallar
    assert nmt.choose(settings, "en", "ca", books=True)[0] == "nmt"
    monkeypatch.setattr(nmt, "model_ready", lambda m: False)
    assert nmt.choose(settings, "en", "ca", books=True) == ("ollama", None)
    # otro idioma con la preferencia guardada: sin cambios
    settings.translation_engines = {"es": "salamandrata"}
    assert nmt.choose(settings, "en", "es")[0] != "salamandrata"


def test_12b_setting_falls_back_on_small_machines(settings, monkeypatch):
    settings.translategemma_model = "translategemma:12b"
    monkeypatch.setattr(llmtrans, "total_ram_gb", lambda: 15.7)
    assert llmtrans.model_for(settings, "translategemma") == llmtrans.TGEMMA_4B
    monkeypatch.setattr(llmtrans, "total_ram_gb", lambda: 31.0)
    assert llmtrans.model_for(settings, "translategemma") == llmtrans.TGEMMA_12B


def test_books_keep_aina_when_a_new_engine_is_chosen(settings, monkeypatch):
    from mis.engines import booktrans
    from mis.ui.book_dialog import estimate

    monkeypatch.setattr(nmt, "package_available", lambda: True)
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    settings.translation_engines = {"ca": "salamandrata"}
    bt = booktrans.BookTranslator(settings, "en", "ca")
    assert bt.engine == "nmt" and bt.label.startswith("Aina")
    assert "Aina" in estimate(settings, "en", "ca", 50000)


def test_diagnostics_reports_the_chosen_engine(settings, sentence_ollama, monkeypatch):
    from mis.engines import diagnostics

    settings.translation_engines = {"ca": "salamandrata"}
    c = diagnostics.check_catalan_translator(settings)
    assert "SalamandraTA" in c.name and c.status == diagnostics.OK and "libros" in c.message
    del sentence_ollama.models[llmtrans.SALAMANDRA_TAG]
    c = diagnostics.check_catalan_translator(settings)
    assert c.status == diagnostics.WARN and "Ajustes › Traducción" in c.hint


# --- huellas -------------------------------------------------------------------------

@needs_ffmpeg
def test_pipeline_fingerprints(settings, sample_video, fake_whisper, sentence_ollama, fake_aina):  # noqa: F811
    from mis.jobs import documents as docs
    from mis.jobs.model import Stage
    from mis.jobs.pipeline import fingerprint

    opts = {**BASE, "target_languages": ["ca"], "formats": ["srt"], "source_language": "es"}
    ok, job = run(settings, sample_video, **opts)
    assert ok, job.error
    src = [s.text for s in docs.load_transcript(job).segments]
    m = nmt.find("es", "ca")
    # la huella de Aina no cambia (no se retraducen trabajos anteriores)
    assert job.stage(Stage.TRANSLATE).info["keys"]["ca"] == fingerprint(
        "translate-nmt", src, "ca", m.repo, nmt.info(m).get("revision"), [], settings.spellcheck_translations)
    # con TranslateGemma: huella propia con el nombre y el digest del modelo
    settings.translation_engines = {"ca": "translategemma"}
    ok, job = run(settings, None, job=job)
    assert ok, job.error
    key = job.stage(Stage.TRANSLATE).info["keys"]["ca"]
    assert key == fingerprint("translate-llm", src, "ca", "translategemma", "translategemma:4b", "sha256:tg4", [],
                              settings.spellcheck_translations)
    ca = docs.load_translation(job, "ca")
    assert ca.meta["engine"] == "translategemma" and ca.segments[0].text.startswith("TG ")
    assert job.engines["translation"]["by_language"]["ca"] == "TranslateGemma 4B"
    n = len(sentence_ollama.chats)
    ok, job = run(settings, None, job=job)  # mismo modelo: se reutiliza
    assert ok and len(sentence_ollama.chats) == n
    sentence_ollama.models["translategemma:4b"] = "sha256:otra"  # modelo actualizado: se retraduce
    ok, job = run(settings, None, job=job)
    assert ok and len(sentence_ollama.chats) > n


# --- comparar varios motores ---------------------------------------------------------

def test_alternatives_list_every_engine(settings, sentence_ollama, monkeypatch):
    from mis.ui.compare_dialog import alternatives

    monkeypatch.setattr(nmt, "package_available", lambda: True)
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    keys = [e["key"] for e in alternatives(settings, "en", "ca", "nmt")]
    assert keys == ["ollama", "translategemma", "salamandrata"]
    del sentence_ollama.models[llmtrans.SALAMANDRA_TAG]
    sal = [e for e in alternatives(settings, "en", "ca", "nmt") if e["key"] == "salamandrata"][0]
    assert not sal["ok"] and "Ajustes › Traducción" in sal["why"]
    assert [e["key"] for e in alternatives(settings, "en", "fr", "ollama")] == []  # sin Aina ni los nuevos


def test_compare_several_engines_one_column_each(qtbot, settings, sentence_ollama, fake_aina):  # noqa: F811
    from PySide6.QtCore import Qt

    from mis.ui.compare_dialog import CompareDialog

    m = nmt.find("en", "ca")
    engines = [(m.label, lambda: nmt.NMTTranslator(settings, m)),
               ("TranslateGemma 4B", lambda: llmtrans.LLMSentenceTranslator(settings, llmtrans.TGEMMA_4B)),
               ("SalamandraTA 7B", lambda: llmtrans.LLMSentenceTranslator(settings, llmtrans.SALAMANDRA))]
    segs = SEGS[:2]
    dlg = CompareDialog(settings, "en", "ca", engines, None, [4, 7], segs, ["Quin és el quart manament?", "x"], 0.0)
    qtbot.addWidget(dlg)
    ok_btn = dlg.buttons.button(dlg.buttons.StandardButton.Ok)
    qtbot.waitUntil(ok_btn.isEnabled, timeout=10000)
    assert dlg.table.columnCount() == 3 + 3
    assert dlg.table.item(0, 3).text() == "WHAT IS THE FOURTH COMMANDMENT?"
    assert dlg.table.item(0, 4).text() == "TG WHAT IS THE FOURTH COMMANDMENT?"
    assert dlg.table.item(0, 5).text() == "SAL WHAT IS THE FOURTH COMMANDMENT?"
    heads = [dlg.table.horizontalHeaderItem(c).text() for c in (3, 4, 5)]
    assert heads[0].endswith("· CPU") and " s" in heads[1] and heads[2].startswith("SalamandraTA 7B\n")
    assert dlg.table.horizontalHeaderItem(4).toolTip()  # en CPU: aviso de OLLAMA_IGPU_ENABLE
    assert not dlg.table.horizontalHeaderItem(3).toolTip()  # Aina siempre en CPU: sin aviso
    # de uno en uno: cada modelo de Ollama sale de la memoria antes del siguiente
    assert sentence_ollama.unloaded == ["translategemma:4b", "salamandrata-7b-v3:q4_k_m"]
    assert not nmt._CACHE
    # una por fila: marcar otra columna desmarca la anterior
    dlg.table.item(1, 4).setCheckState(Qt.CheckState.Checked)
    dlg.table.item(1, 5).setCheckState(Qt.CheckState.Checked)
    assert dlg.table.item(1, 4).checkState() == Qt.CheckState.Unchecked
    dlg._accept()
    assert dlg.chosen == {7: dlg.table.item(1, 5).text()}


@needs_ffmpeg
def test_editor_applies_choice_with_undo(qtbot, settings, sample_video, fake_whisper, sentence_ollama,
                                         fake_aina, monkeypatch):  # noqa: F811
    """Lo elegido entra en el Editor como una edición más (se puede deshacer)."""
    from PySide6.QtWidgets import QDialog

    from mis.ui import compare_dialog
    from mis.ui.segment_editor import COL_TR, SegmentEditor

    ok, job = run(settings, sample_video, **{**BASE, "target_languages": ["ca"], "source_language": "es"})
    assert ok, job.error
    ed = SegmentEditor()
    qtbot.addWidget(ed)
    ed.set_settings(settings)
    ed.set_job(job, force=True)
    ed.lang.setCurrentIndex(ed.lang.findData("ca"))
    ed.show()
    seen = {}

    class Picker:
        def __init__(self, options, parent=None):
            seen["options"] = [e["key"] for e in options]
            self.options = options

        def exec(self):
            return QDialog.DialogCode.Accepted

        def selected(self):
            return [e for e in self.options if e["key"] in ("translategemma", "salamandrata")]

    class Dlg:
        def __init__(self, settings, src, lang, engines, factory, rows, *a, **k):
            seen["engines"] = [n for n, _f in engines]
            self.chosen = {rows[0]: "Triada"}

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(compare_dialog, "EnginePicker", Picker)
    monkeypatch.setattr(compare_dialog, "CompareDialog", Dlg)
    ed.table.selectRow(0)
    before = ed.model.item(0, COL_TR).text()
    ed._compare_engines()
    assert seen["options"] == ["ollama", "translategemma", "salamandrata"]  # sin Aina, que es la actual
    assert seen["engines"] == ["TranslateGemma 4B", "SalamandraTA 7B"]
    assert ed.model.item(0, COL_TR).text() == "Triada" and ed.has_unsaved()
    ed.undo.undo()
    assert ed.model.item(0, COL_TR).text() == before
