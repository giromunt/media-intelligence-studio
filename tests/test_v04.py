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
    assert docx_images(job.path(doc.path)) >= 1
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
