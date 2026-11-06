"""v0.5: revisión de capturas e informe, hablantes, glosarios, modo empaquetado."""

from __future__ import annotations

import json

import pytest

from conftest import needs_ffmpeg
from mis.jobs import analysis_stages as an
from test_v04 import BASE, docx_images, docx_text, run

REPORT = dict(doc_report=True, doc_formats=["docx"], **BASE)


def _doc(job, variant="doc-report"):
    return job.path([o for o in job.outputs if o.variant == variant][0].path)


# --- Revisión de capturas e informe ------------------------------------------------


@needs_ffmpeg
def test_excluding_a_capture_rerenders_without_llm(settings, slideshow, fake_whisper, fake_ollama):
    from mis.engines import scenes

    ok, job = run(settings, slideshow, **REPORT)
    assert ok, job.error
    assert docx_images(_doc(job)) == 3
    calls = len(fake_ollama.requests)
    folder = job.work_dir / "captures"
    cs = scenes.CaptureSet.load(folder)
    cs.excluded.append(cs.captures[1].id)
    cs.save_selection(folder)
    ok, job = run(settings, None, job=job)
    assert ok, job.error
    assert len(fake_ollama.requests) == calls  # ni visión ni resumen
    assert docx_images(_doc(job)) == 2


@needs_ffmpeg
def test_edited_texts_are_used_and_kept(settings, slideshow, fake_whisper, fake_ollama):
    ok, job = run(settings, slideshow, **REPORT)
    assert ok, job.error
    report = an.load_effective_report(job)
    report.title = "Informe revisado por Albert"
    report.sections[0].points = [p for p in report.sections[0].points if p.type != "paráfrasis"]
    an.save_edited_report(job, report)
    assert an.has_edited_report(job)
    calls = len(fake_ollama.requests)
    ok, job = run(settings, None, job=job, doc_formats=["docx", "pdf"])
    assert ok and len(fake_ollama.requests) == calls
    assert "Informe revisado por Albert" in docx_text(_doc(job))
    assert "Se usan los textos del informe revisados por ti." in (job.dir / "job.log").read_text(encoding="utf-8")
    # La versión automática sigue intacta
    assert an.load_report_data(job)["report"]["title"] == "Informe de prueba"


@needs_ffmpeg
def test_redoing_the_analysis_sets_edits_aside(settings, slideshow, fake_whisper, fake_ollama):
    ok, job = run(settings, slideshow, **REPORT)
    report = an.load_effective_report(job)
    old_key = an.load_report_data(job)["key"]
    report.title = "Retocado"
    an.save_edited_report(job, report, old_key)
    job.force_stages.append("analysis")
    job.save()
    ok, job = run(settings, None, job=job)
    assert ok, job.error
    assert not an.has_edited_report(job)
    assert list((job.work_dir / "analysis").glob("report.edited.*.bak"))
    assert "Retocado" not in docx_text(_doc(job))
    with pytest.raises(Exception, match="se ha rehecho"):
        an.save_edited_report(job, report, "otra-clave")


@needs_ffmpeg
def test_manual_frame_triggers_reanalysis(settings, slideshow, fake_whisper, fake_ollama):
    from mis.engines import scenes
    from mis.engines.ffmpeg import FFmpegTools

    ok, job = run(settings, slideshow, **REPORT)
    n_vision = len(fake_ollama.vision_requests)
    cap = scenes.add_manual(FFmpegTools.from_settings(settings), job.work_media(), 12.5, job.work_dir / "captures")
    assert cap.manual and (job.work_dir / "captures" / cap.file).exists()
    ok, job = run(settings, None, job=job)
    assert ok, job.error
    assert len(fake_ollama.vision_requests) == n_vision + 1  # solo la nueva
    assert cap.id in an.load_report_data(job)["report"]["captures"]
    assert docx_images(_doc(job)) == 4
    # Una captura irrelevante para la IA pero añadida a mano se mantiene
    scenes.remove_manual(job.work_dir / "captures", cap.id)
    assert not (job.work_dir / "captures" / cap.file).exists()


@needs_ffmpeg
def test_review_panel(qtbot, settings, slideshow, fake_whisper, fake_ollama):
    from PySide6.QtCore import Qt

    from mis.engines import scenes
    from mis.ui.report_review import ReportReview

    ok, job = run(settings, slideshow, **REPORT)
    panel = ReportReview()
    qtbot.addWidget(panel)
    panel.set_job(job)
    assert panel.caps.count() == 3
    assert all(panel.caps.item(i).checkState() == Qt.CheckState.Checked for i in range(3))
    panel.caps.item(0).setCheckState(Qt.CheckState.Unchecked)
    cs = scenes.CaptureSet.load(job.work_dir / "captures")
    assert cs.excluded == [cs.captures[0].id]
    assert "unos segundos" in panel.status.text()
    # Editar textos
    panel.title_edit.setText("Mi título")
    panel.title_edit.textEdited.emit("Mi título")
    ed = panel._section_editors[0]
    ed.points.item(0, 2).setText("Texto corregido a mano")
    assert panel.save_texts()
    r = an.load_effective_report(job)
    assert r.title == "Mi título"
    assert r.sections[0].points[0].text == "Texto corregido a mano"
    assert r.sections[0].points[0].flags == []  # el usuario lo ha revisado
    # Volver a marcar
    panel.caps.item(0).setCheckState(Qt.CheckState.Checked)
    assert scenes.CaptureSet.load(job.work_dir / "captures").excluded == []
    with qtbot.waitSignal(panel.apply_requested, timeout=1000):
        panel.apply_btn.click()


@needs_ffmpeg
def test_including_an_irrelevant_capture(qtbot, settings, slideshow, fake_whisper, fake_ollama):
    from PySide6.QtCore import Qt

    from mis.ui.report_review import ReportReview

    fake_ollama.vision_answer = {**fake_ollama.vision_answer, "relevant": False}
    ok, job = run(settings, slideshow, **REPORT)
    assert ok, job.error
    panel = ReportReview()
    qtbot.addWidget(panel)
    panel.set_job(job)
    assert panel.caps.item(0).checkState() == Qt.CheckState.Unchecked
    panel.caps.item(0).setCheckState(Qt.CheckState.Checked)
    assert panel.needs_reanalysis() == 1 and "volverá a analizar" in panel.status.text()
    ok, job = run(settings, None, job=job)
    assert ok, job.error
    assert docx_images(_doc(job)) == 1


# --- Hablantes ------------------------------------------------------------------------

FAKE_SHERPA = '''
import json, os
from types import SimpleNamespace as NS

def _cfg(**kw):
    return NS(**kw)

OfflineSpeakerSegmentationPyannoteModelConfig = _cfg
OfflineSpeakerSegmentationModelConfig = _cfg
SpeakerEmbeddingExtractorConfig = _cfg
FastClusteringConfig = _cfg

class OfflineSpeakerDiarizationConfig:
    def __init__(self, **kw):
        self.__dict__.update(kw)
    def validate(self):
        return os.path.exists(self.segmentation.pyannote.model) and os.path.exists(self.embedding.model)

class _Result(list):
    def sort_by_start_time(self):
        return sorted(self, key=lambda s: s.start)

class OfflineSpeakerDiarization:
    sample_rate = 16000
    def __init__(self, cfg):
        self.cfg = cfg
        log = os.environ.get("FAKE_SHERPA_LOG")
        if log:
            open(log, "a").write(json.dumps({"clusters": cfg.clustering.num_clusters,
                                             "threshold": cfg.clustering.threshold}) + "\\n")
    def process(self, audio, callback=None):
        for i in range(1, 4):
            if callback:
                callback(i, 3)
        # Voz «7» habla primero, luego «3», y vuelve «7»
        return _Result([NS(start=0.0, end=2.1, speaker=7), NS(start=4.0, end=6.0, speaker=7),
                        NS(start=2.1, end=3.9, speaker=3)])
'''


@pytest.fixture
def fake_sherpa(tmp_path, monkeypatch):
    from mis.engines import speakers

    pkg = tmp_path / "sherpapkg" / "sherpa_onnx"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(FAKE_SHERPA, encoding="utf-8")
    import os

    monkeypatch.setenv("PYTHONPATH", str(pkg.parent) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    monkeypatch.setenv("FAKE_SHERPA_LOG", str(tmp_path / "sherpa.log"))
    monkeypatch.setattr(speakers, "package_available", lambda: True)
    speakers.models_dir().mkdir(parents=True, exist_ok=True)
    speakers.segmentation_path().write_bytes(b"x")
    speakers.embedding_path().write_bytes(b"x")
    return tmp_path / "sherpa.log"


def test_assign_speakers_by_overlap():
    from mis.engines.speakers import Turn, assign
    from mis.subtitles.model import Segment

    turns = [Turn(0, 2.1, "S1"), Turn(2.1, 3.9, "S2"), Turn(4.0, 6.0, "S1")]
    segs = [Segment(0, 2, "a"), Segment(2, 4, "b"), Segment(4, 5.8, "c"), Segment(6.5, 7, "d"), Segment(9, 10, "e")]
    assert assign(segs, turns) == ["S1", "S2", "S1", "S1", None]  # 6,5 s: turno cercano; 9 s: nadie


@needs_ffmpeg
def test_speakers_end_to_end(settings, sample_video, fake_whisper, fake_ollama, fake_sherpa):
    from mis.engines.speakers import SpeakerData
    from mis.jobs.model import Stage

    opts = {**BASE, "formats": ["txt", "srt", "json"], "speakers": True, "num_speakers": 2,
            "speaker_in_subtitles": True, "doc_transcript": True, "doc_formats": ["docx"]}
    ok, job = run(settings, sample_video, **opts)
    assert ok, job.error
    assert job.stage(Stage.SPEAKERS).state == "done"
    assert json.loads(fake_sherpa.read_text().splitlines()[0])["clusters"] == 2
    data = SpeakerData.load(job.work_dir)
    assert data.speaker_ids() == ["S1", "S2"]  # numerados por orden de aparición
    out = {o.kind: job.path(o.path) for o in job.outputs if o.variant == "original"}
    txt = out["txt"].read_text(encoding="utf-8-sig")
    assert txt.startswith("Hablante 1: Hola a todos") and "Hablante 2: Hoy hablamos" in txt
    srt = out["srt"].read_text(encoding="utf-8-sig")
    assert "Hablante 1: Hola" in srt and "Hablante 2: Hoy" in srt
    assert json.loads(out["json"].read_text(encoding="utf-8"))["segments"][1]["speaker"] == "Hablante 2"
    assert "Hablante 2:" in docx_text(_doc(job, "doc-transcript"))
    # Nombres y corrección manual: sin volver a identificar
    data.names = {"S1": "Ana", "S2": "Luis"}
    from mis.subtitles.model import Segment

    data.set_override(Segment(4.0, 5.8, ""), "S2")
    data.save(job.work_dir)
    n = len(fake_sherpa.read_text().splitlines())
    ok, job = run(settings, None, job=job, speaker_in_subtitles=False)
    assert ok and len(fake_sherpa.read_text().splitlines()) == n
    txt = out["txt"].read_text(encoding="utf-8-sig")
    assert txt.startswith("Ana: Hola a todos") and "Luis: Hoy hablamos de 3 temas. Gracias" in txt
    assert "Ana" not in out["srt"].read_text(encoding="utf-8-sig")
    # Cambiar el número de personas vuelve a identificar y conserva los nombres
    ok, job = run(settings, None, job=job, num_speakers=0)
    assert ok and len(fake_sherpa.read_text().splitlines()) == n + 1
    assert SpeakerData.load(job.work_dir).names == {"S1": "Ana", "S2": "Luis"}


@needs_ffmpeg
def test_speakers_without_models_explains(settings, sample_video, fake_whisper, fake_ollama, fake_sherpa):
    from mis.engines import speakers

    speakers.embedding_path().unlink()
    ok, job = run(settings, sample_video, **{**BASE, "speakers": True})
    assert not ok and "Ajustes › Hablantes" in job.error["hint"]


def test_speaker_model_download_is_verified(monkeypatch, tmp_path):
    """La descarga comprueba SHA-256 y extrae solo el modelo del paquete."""
    import hashlib
    import io
    import tarfile

    from mis.core import download as dl
    from mis.engines import speakers

    payload = b"modelo-onnx"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        for name, data in ((speakers.SEGMENTATION["member"], payload), ("../malicioso.sh", b"rm -rf")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    archive = buf.getvalue()
    emb = b"embedding"
    monkeypatch.setitem(speakers.SEGMENTATION, "sha256", hashlib.sha256(archive).hexdigest())
    monkeypatch.setitem(speakers.SEGMENTATION, "member_sha256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setitem(speakers.EMBEDDING, "sha256", hashlib.sha256(emb).hexdigest())

    class Resp(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(dl.urllib.request, "urlopen",
                        lambda req, timeout=0: Resp(archive if req.full_url.endswith(".bz2") else emb))
    speakers.download_models()
    assert speakers.models_ready()
    assert speakers.segmentation_path().read_bytes() == payload
    assert not (speakers.models_dir().parent / "malicioso.sh").exists()
    assert not list(speakers.models_dir().glob("*.part")) and not list(speakers.models_dir().glob("*.bz2"))
    # Un archivo alterado se descarta
    speakers.embedding_path().unlink()
    monkeypatch.setitem(speakers.EMBEDDING, "sha256", "0" * 64)
    with pytest.raises(Exception, match="no coincide"):
        speakers.download_models()
    assert not speakers.embedding_path().exists()


@pytest.mark.skipif(not __import__("os").environ.get("MIS_REAL_SPEAKER_TEST"),
                    reason="Prueba con modelos reales: MIS_REAL_SPEAKER_TEST=<carpeta con modelos y WAV>")
def test_real_diarization(settings, monkeypatch):
    import os
    import shutil
    from pathlib import Path

    from mis.engines import speakers

    src = Path(os.environ["MIS_REAL_SPEAKER_TEST"])
    speakers.models_dir().mkdir(parents=True, exist_ok=True)
    shutil.copy(src / "sherpa-onnx-pyannote-segmentation-3-0" / "model.int8.onnx", speakers.segmentation_path())
    shutil.copy(src / "wespeaker_en_voxceleb_resnet34_LM.onnx", speakers.embedding_path())
    out = Path(settings.workspace_dir) / "turns.json"
    turns = speakers.diarize(settings, src / "0-four-speakers-zh.wav", out, num_speakers=4)
    assert len({t.speaker for t in turns}) == 4
    auto = speakers.diarize(settings, src / "0-four-speakers-zh.wav", out, num_speakers=0)
    assert len({t.speaker for t in auto}) >= 2


# --- Vocabulario, glosario del trabajo y posición -------------------------------------


def test_vocabulary_prompt_and_glossary_merge():
    from mis.jobs.pipeline import merge_glossaries, vocabulary_prompt

    assert vocabulary_prompt("Talarico, NIIF; Innovamat\nTalarico") == "Talarico, NIIF, Innovamat"
    assert vocabulary_prompt("", "") == ""
    merged = merge_glossaries([("Sabbath", "sábado"), ("bill", "factura")], [("bill", "proyecto de ley")])
    assert merged == [("Sabbath", "sábado"), ("bill", "proyecto de ley")]


@needs_ffmpeg
def test_job_vocabulary_and_glossary(settings, sample_video, fake_whisper, fake_ollama, tmp_path, monkeypatch):
    log = tmp_path / "prompt.log"
    monkeypatch.setenv("FAKE_WHISPER_LOG", str(log))
    settings.glossary = "temas = asuntos"
    opts = {**BASE, "target_languages": ["en"], "vocabulary": "Talarico", "glossary": "temas = topics"}
    ok, job = run(settings, sample_video, **opts)
    assert ok, job.error
    assert log.read_text(encoding="utf-8").splitlines()[0] == "Talarico"
    system = [r for r in fake_ollama.requests if "Mandatory glossary" in r["messages"][0]["content"]][0]
    sys_text = system["messages"][0]["content"]
    assert "temas => topics" in sys_text and "asuntos" not in sys_text
    # Cambiar solo el glosario retraduce pero no retranscribe
    n_prompts = len(log.read_text(encoding="utf-8").splitlines())
    n_req = len(fake_ollama.requests)
    ok, job = run(settings, None, job=job, glossary="temas = subjects")
    assert ok and len(fake_ollama.requests) > n_req
    assert len(log.read_text(encoding="utf-8").splitlines()) == n_prompts


@needs_ffmpeg
def test_jobs_without_vocabulary_keep_old_transcription_key(settings, sample_video, fake_whisper, fake_ollama):
    """Actualizar a v0.5 no obliga a retranscribir trabajos anteriores."""
    from mis.jobs.model import Stage
    from mis.jobs.pipeline import file_identity, fingerprint

    ok, job = run(settings, sample_video, **BASE)
    expected = fingerprint("whisper", file_identity(job.work_dir / "audio.wav"), job.options.whisper_model,
                           job.options.source_language, settings.whisper_backend)
    assert job.stage(Stage.TRANSCRIBE).key == expected


def test_subtitle_position_top(settings):
    from mis.engines.ffmpeg import build_force_style

    assert "Alignment=2" in build_force_style(settings)
    settings.burn_position = "top"
    assert "Alignment=8" in build_force_style(settings)
