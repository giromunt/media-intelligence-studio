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
