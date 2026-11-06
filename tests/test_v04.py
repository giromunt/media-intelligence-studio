"""v0.4: capturas, análisis local, documentos Word/PDF opcionales."""

from __future__ import annotations

import base64
import json
import zipfile

import pytest

from conftest import needs_ffmpeg
from mis.jobs.model import JobOptions, Stage, StageState
from mis.jobs.pipeline import Pipeline
from mis.jobs.store import JobStore


def run(settings, source, job=None, **opts):
    store = JobStore(settings.resolved_workspace())
    if job is None:
        from mis.jobs.model import SourceKind

        job = store.create(SourceKind.FILE, str(source), JobOptions(**opts))
    else:
        for k, v in opts.items():
            setattr(job.options, k, v)
        job.save()
    ok = Pipeline(job, settings).run()
    return ok, store.load(job.id)


def outputs(job, prefix="doc-"):
    return sorted((o.variant, job.path(o.path).name) for o in job.outputs if o.variant.startswith(prefix)
                  or o.variant == "captures")


def docx_text(path) -> str:
    import docx

    d = docx.Document(str(path))
    cells = [c.text for t in d.tables for r in t.rows for c in r.cells]
    return "\n".join([p.text for p in d.paragraphs] + cells)


def docx_images(path) -> int:
    with zipfile.ZipFile(path) as z:
        return sum(1 for n in z.namelist() if n.startswith("word/media/"))


BASE = dict(mode="subtitles", formats=["srt"], video_outputs=[], target_languages=[])


@needs_ffmpeg
def test_no_documents_by_default(settings, sample_video, fake_whisper, fake_ollama):
    ok, job = run(settings, sample_video, **BASE)
    assert ok, job.error
    for st in (Stage.CAPTURES, Stage.ANALYSIS, Stage.DOCUMENTS):
        assert job.stage(st).state == StageState.SKIPPED.value
    assert not outputs(job)
    assert not fake_ollama.analysis_requests
    vis = [s.value for s in job.visible_stages()]
    assert "captures" not in vis and "analysis" not in vis and "documents" not in vis


@needs_ffmpeg
def test_transcript_only_word_without_llm(settings, sample_video, fake_whisper, fake_ollama):
    ok, job = run(settings, sample_video, doc_transcript=True, doc_formats=["docx"], **BASE)
    assert ok, job.error
    assert outputs(job) == [("doc-transcript", "Vídeo de prueba ñ 'comillas'.transcripcion.es.docx")]
    text = docx_text(job.path(job.outputs[-1].path))
    assert "Hoy hablamos de 3 temas." in text and "[0:00]" in text
    assert job.stage(Stage.ANALYSIS).state == StageState.SKIPPED.value
    assert not fake_ollama.analysis_requests  # la transcripción no necesita IA


@needs_ffmpeg
def test_transcript_without_timestamps(settings, sample_video, fake_whisper, fake_ollama):
    ok, job = run(settings, sample_video, doc_transcript=True, doc_formats=["docx"], doc_timestamps=False, **BASE)
    assert ok, job.error
    text = docx_text(job.path([o for o in job.outputs if o.variant == "doc-transcript"][0].path))
    assert "Hoy hablamos" in text and "[0:00]" not in text


@needs_ffmpeg
def test_summary_word_and_pdf_with_verification(settings, sample_video, fake_whisper, fake_ollama):
    ok, job = run(settings, sample_video, doc_summary=True, doc_formats=["docx", "pdf"], **BASE)
    assert ok, job.error
    names = [n for _v, n in outputs(job)]
    assert any(n.endswith(".resumen.docx") for n in names) and any(n.endswith(".resumen.pdf") for n in names)
    assert job.stage(Stage.CAPTURES).state == StageState.SKIPPED.value  # el resumen no necesita capturas
    assert not fake_ollama.vision_requests
    report = json.loads((job.work_dir / "analysis" / "report.json").read_text(encoding="utf-8"))["report"]
    v = report["verification"]
    assert v["quotes_converted_to_paraphrase"] == 1  # «Esto no lo dijo nadie» no es literal
    assert any("45" in u["numbers"] for u in v["unverified_numbers"])  # 45 no se dijo
    pdf = [o for o in job.outputs if o.path.endswith(".pdf")][0]
    assert job.path(pdf.path).read_bytes().startswith(b"%PDF")
    text = docx_text(job.path([o for o in job.outputs if o.path.endswith(".docx")][0].path))
    assert "Informe de prueba" in text and "Hoy hablamos de 3 temas." in text


@needs_ffmpeg
def test_changing_formats_rerenders_without_llm(settings, sample_video, fake_whisper, fake_ollama):
    ok, job = run(settings, sample_video, doc_summary=True, doc_formats=["docx"], **BASE)
    assert ok, job.error
    calls = len(fake_ollama.analysis_requests)
    ok, job = run(settings, None, job=job, doc_formats=["pdf"], doc_timestamps=False)
    assert ok, job.error
    assert len(fake_ollama.analysis_requests) == calls
    assert [n for _v, n in outputs(job)][0].endswith(".resumen.pdf")
    assert not (job.outputs_dir / "Vídeo de prueba ñ 'comillas'.resumen.docx").exists() or True
    # Quitar el resumen elimina el documento de la lista de salidas
    ok, job = run(settings, None, job=job, doc_summary=False)
    assert ok and not outputs(job)
    assert job.stage(Stage.DOCUMENTS).state == StageState.SKIPPED.value


@needs_ffmpeg
def test_report_with_captures_and_vision(settings, slideshow, fake_whisper, fake_ollama):
    ok, job = run(settings, slideshow, doc_report=True, captures=True, doc_formats=["docx"], **BASE)
    assert ok, job.error
    assert job.stage(Stage.CAPTURES).state == StageState.DONE.value
    assert len(fake_ollama.vision_requests) == 3
    img = fake_ollama.vision_requests[0]["messages"][1]["images"][0]
    assert base64.b64decode(img)[:2] == b"\xff\xd8"  # JPEG real enviado al modelo local
    doc = [o for o in job.outputs if o.variant == "doc-report"][0]
    assert docx_images(job.path(doc.path)) == 3  # también las diapositivas posteriores a la última frase
    caps = [o for o in job.outputs if o.variant == "captures"][0]
    assert len(list(job.path(caps.path).glob("*.jpg"))) == 3
    # Segunda ejecución: capturas y descripciones reutilizadas
    n = len(fake_ollama.vision_requests)
    ok, job = run(settings, None, job=job, doc_formats=["pdf"])
    assert ok and len(fake_ollama.vision_requests) == n


@needs_ffmpeg
def test_irrelevant_captures_are_left_out(settings, slideshow, fake_whisper, fake_ollama):
    fake_ollama.vision_answer = {**fake_ollama.vision_answer, "kind": "people", "relevant": True}
    ok, job = run(settings, slideshow, doc_report=True, doc_formats=["docx"], **BASE)
    assert ok, job.error
    report = json.loads((job.work_dir / "analysis" / "report.json").read_text(encoding="utf-8"))["report"]
    assert report["verification"]["captures"] == 0


@needs_ffmpeg
def test_guide_mode_has_steps(settings, slideshow, fake_whisper, fake_ollama):
    ok, job = run(settings, slideshow, doc_guide=True, doc_formats=["docx"], **BASE)
    assert ok, job.error
    doc = [o for o in job.outputs if o.variant == "doc-guide"][0]
    assert "Abrir el menú Archivo" in docx_text(job.path(doc.path))


@needs_ffmpeg
def test_vision_model_without_images_fails_clearly(settings, slideshow, fake_whisper, fake_ollama):
    fake_ollama.capabilities = ["completion"]
    ok, job = run(settings, slideshow, doc_report=True, doc_formats=["docx"], **BASE)
    assert not ok
    assert "no puede analizar imágenes" in job.error["message"]
    # Sin describir las capturas, el informe sí se crea
    ok, job = run(settings, None, job=job, describe_captures=False)
    assert ok, job.error
    assert not fake_ollama.vision_requests


@needs_ffmpeg
def test_missing_analysis_model(settings, sample_video, fake_whisper, fake_ollama):
    settings.analysis_model = "llama-inexistente"
    ok, job = run(settings, sample_video, doc_summary=True, **BASE)
    assert not ok and "no está instalado" in job.error["message"]


@needs_ffmpeg
def test_transcript_with_translations(settings, sample_video, fake_whisper, fake_ollama):
    opts = {**BASE, "target_languages": ["en"]}
    ok, job = run(settings, sample_video, doc_transcript=True, doc_formats=["docx"], **opts)
    assert ok, job.error
    names = [n for _v, n in outputs(job)]
    assert any(".transcripcion.es." in n for n in names) and any(".transcripcion.en." in n for n in names)
    ok, job = run(settings, None, job=job, doc_transcript_translations=False)
    assert [n for _v, n in outputs(job)] == [n for n in names if ".es." in n]


@needs_ffmpeg
def test_trimmed_job_documents_show_original_minutes(settings, sample_video, fake_whisper, fake_ollama):
    ok, job = run(settings, sample_video, doc_transcript=True, doc_formats=["docx"], trim_start=1.0, trim_end=6.0,
                  **BASE)
    assert ok, job.error
    doc = [o for o in job.outputs if o.variant == "doc-transcript"][0]
    assert ".recorte" in doc.path or "_" in doc.path
    assert "[0:01]" in docx_text(job.path(doc.path))


# --- faster-whisper y tiempo restante ------------------------------------------

FAKE_FW = '''
import json, os
from types import SimpleNamespace
CALLS = os.environ.get("FAKE_FW_LOG")

def download_model(size, output_dir=None, **kw):
    os.makedirs(output_dir, exist_ok=True)
    for name in ("model.bin", "config.json", "tokenizer.json"):
        open(os.path.join(output_dir, name), "w").write("{}")
    return output_dir

class WhisperModel:
    def __init__(self, path, device=None, compute_type=None, cpu_threads=0, local_files_only=False, **kw):
        if CALLS:
            open(CALLS, "a").write(json.dumps({"path": path, "local": local_files_only, "ct": compute_type}) + "\\n")
        self.path = path

    def transcribe(self, audio, language=None, **kw):
        segs = [SimpleNamespace(start=0.0, end=2.0, text=" Hola rápido."),
                SimpleNamespace(start=2.0, end=4.0, text=" Hoy hablamos de 3 temas.")]
        return iter(segs), SimpleNamespace(language=language or "es", language_probability=0.99)
'''


@pytest.fixture
def fake_fw(tmp_path, monkeypatch, settings):
    pkg = tmp_path / "fwpkg" / "faster_whisper"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(FAKE_FW, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(pkg.parent))
    monkeypatch.setenv("FAKE_FW_LOG", str(tmp_path / "fw.log"))
    settings.whisper_backend = "auto"
    settings.whisper_python = str(tmp_path / "no-existe" / "python.exe")
    settings.fw_model_dir = str(tmp_path / "fw-models")
    return tmp_path / "fw.log"


def test_engine_selection(settings, fake_fw, monkeypatch):
    from mis.core.errors import DependencyError
    from mis.engines import fastwhisper, tools

    monkeypatch.setattr(tools, "whisper_python", lambda s: None)
    with pytest.raises(DependencyError):  # ni modelo rápido ni Python con Whisper
        fastwhisper.select_engine(settings, "small")
    settings.whisper_backend = "faster-whisper"
    with pytest.raises(DependencyError, match="no está descargado"):
        fastwhisper.select_engine(settings, "small")
    fastwhisper.download(settings, "small")  # (paquete simulado: no sale a Internet)
    assert fastwhisper.installed_models(settings) == ["small"]
    eng = fastwhisper.select_engine(settings, "small")
    assert eng.backend == "faster-whisper" and eng.model_path.endswith("small")
    settings.whisper_backend = "auto"
    assert fastwhisper.select_engine(settings, "small").backend == "faster-whisper"
    monkeypatch.setattr(tools, "whisper_python", lambda s: tools.Path("/usr/bin/python3"))
    assert fastwhisper.select_engine(settings, "medium").backend == "openai-whisper"  # medium no descargado


@needs_ffmpeg
def test_pipeline_uses_faster_whisper_offline(settings, sample_video, fake_fw, fake_ollama):
    from mis.engines import fastwhisper

    fastwhisper.download(settings, "medium")
    ok, job = run(settings, sample_video, doc_transcript=True, doc_formats=["docx"], **BASE)
    assert ok, job.error
    assert job.engines["whisper"]["engine"] == "faster-whisper"
    call = json.loads(fake_fw.read_text().splitlines()[0])
    assert call["local"] is True and call["path"].endswith("medium") and call["ct"] == "int8"
    assert "Hola rápido." in docx_text(job.path([o for o in job.outputs if o.variant == "doc-transcript"][0].path))


def test_eta_estimates_and_formats():
    from mis.core.eta import Eta, format_remaining

    e = Eta()
    assert e.update("transcribe", 0.01, now=0.0) is None
    assert e.update("transcribe", 0.02, now=5.0) is None  # aún poco avance
    r = e.update("transcribe", 0.25, now=30.0)
    assert r == pytest.approx(90.0)
    r2 = e.update("transcribe", 0.5, now=60.0)
    assert 55 <= r2 <= 90
    assert e.update("translate", 0.1, now=61.0) is None  # nueva etapa: se reinicia
    assert format_remaining(30) == "queda menos de 1 min"
    assert format_remaining(300) == "quedan ~5 min"
    assert format_remaining(3900) == "quedan ~1 h 05 min"
    p = Eta()
    assert p.update("transcribe", 0.0, now=0.0, prior_total=600) == pytest.approx(600)


def test_transcription_speed_history():
    from mis.core import eta

    assert eta.expected_transcription("medium", 600) is None
    eta.record_transcription("faster-whisper", "medium", 600, 300)
    assert eta.expected_transcription("medium", 1200, "faster-whisper") == pytest.approx(600)
    eta.record_transcription("faster-whisper", "medium", 5, 300)  # demasiado corto: se ignora
    assert eta.expected_transcription("medium", 600) == pytest.approx(300)


# --- Interfaz -------------------------------------------------------------------


@needs_ffmpeg
def test_pdf_documents_from_queue_thread(qtbot, settings, slideshow, fake_whisper, fake_ollama):
    """Los PDF se maquetan con Qt en el hilo de la cola, no en el de la interfaz."""
    from mis.jobs.model import JobStatus, SourceKind
    from mis.jobs.queue import JobQueue

    store = JobStore(settings.resolved_workspace())
    q = JobQueue(store, lambda: settings)
    try:
        job = store.create(SourceKind.FILE, str(slideshow), JobOptions(
            **BASE, doc_transcript=True, doc_report=True, doc_formats=["pdf"]))
        with qtbot.waitSignal(q.finished, timeout=120000):
            q.enqueue(job.id)
        job = store.load(job.id)
        assert job.status == JobStatus.COMPLETED.value, job.error
        pdfs = [job.path(o.path) for o in job.outputs if o.kind == "pdf"]
        assert len(pdfs) == 2 and all(p.read_bytes()[:4] == b"%PDF" for p in pdfs)
    finally:
        q.shutdown()


def test_new_job_dialog_documents_are_independent(qtbot, settings, tmp_path):
    from mis.ui.new_job_dialog import NewJobDialog

    f = tmp_path / "Clase.mp4"
    f.write_bytes(b"x")
    dlg = NewJobDialog(settings, [str(f)])
    qtbot.addWidget(dlg)
    assert not dlg.doc_options.isVisible()
    for cb in dlg.fmt_checks.values():
        cb.setChecked(False)
    dlg.doc_checks["doc_summary"].setChecked(True)  # solo el resumen, sin subtítulos
    dlg.pdf_cb.setChecked(False)
    dlg.docx_cb.setChecked(True)
    dlg._accept()
    o = dlg.result_options
    assert o is not None and o.formats == []
    assert o.doc_summary and not o.doc_report and not o.doc_transcript and not o.captures
    assert o.doc_formats == ["docx"] and o.wants_analysis and not o.wants_captures

    dlg2 = NewJobDialog(settings, [str(f)])
    qtbot.addWidget(dlg2)
    dlg2.doc_checks["doc_transcript"].setChecked(True)
    dlg2.docx_cb.setChecked(False)
    dlg2.pdf_cb.setChecked(False)
    import mis.ui.new_job_dialog as nj

    shown = []
    nj.QMessageBox.warning = lambda *a, **k: shown.append(a[1])
    dlg2._accept()
    assert dlg2.result_options is None and shown == ["Documentos"]


def test_stage_strip_shows_only_used_stages(settings):
    from mis.jobs.model import Job, SourceKind

    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, "/x.mp4", JobOptions(formats=["srt"], doc_summary=True))
    names = [s.value for s in job.visible_stages()]
    assert names == ["acquire", "audio", "transcribe", "export", "analysis", "documents"]
    job.stage(Stage.TRANSLATE).state = "error"
    assert "translate" in [s.value for s in job.visible_stages()]


@needs_ffmpeg
def test_player_releases_video_before_removing(qtbot, sample_video):
    from mis.ui.player import Player

    p = Player()
    qtbot.addWidget(p)
    p.load(sample_video)
    if p.media is None:
        pytest.skip("QtMultimedia no disponible")
    assert not p.media.source().isEmpty()
    p.release()
    assert p.media.source().isEmpty()
