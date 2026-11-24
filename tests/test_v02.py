"""Funciones de la versión 0.2: editor sincronizado, reproductor, rehacer etapas,
cola persistente, miniaturas, logo y vista previa de estilo."""

import json
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from mis.jobs import documents as docs
from mis.jobs.model import JobOptions, JobStatus, SourceKind, Stage
from mis.jobs.pipeline import Pipeline
from mis.jobs.store import JobStore


@pytest.fixture
def done_job(settings, sample_video, fake_whisper, fake_ollama):
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video),
                       JobOptions(source_language="es", target_languages=["en"], formats=["srt"]))
    assert Pipeline(job, settings).run(), job.error
    return store, store.load(job.id)


@pytest.fixture
def editor(qtbot, settings, done_job):
    from mis.ui.segment_editor import SegmentEditor

    ed = SegmentEditor()
    qtbot.addWidget(ed)
    ed.set_settings(settings)
    ed.set_job(done_job[1], force=True)
    ed.show()
    return ed


# --- Pipeline ---------------------------------------------------------------


@needs_ffmpeg
def test_thumbnail_generated(done_job):
    _store, job = done_job
    thumb = job.work_dir / "thumb.jpg"
    assert thumb.exists() and thumb.stat().st_size > 1000


@needs_ffmpeg
def test_force_stages_redo_only_requested(done_job, settings, fake_ollama):
    store, job = done_job
    n = len(fake_ollama.requests)
    job.force_stages = ["translate"]
    job.save()
    assert Pipeline(store.load(job.id), settings).run()
    job = store.load(job.id)
    assert len(fake_ollama.requests) > n  # se ha vuelto a traducir
    assert "Reutilizado" in job.stage(Stage.TRANSCRIBE).message  # pero no a transcribir
    assert job.force_stages == []


@needs_ffmpeg
def test_force_transcribe(done_job, settings):
    store, job = done_job
    job.force_stages = ["transcribe"]
    job.save()
    assert Pipeline(store.load(job.id), settings).run()
    assert "Reutilizado" not in store.load(job.id).stage(Stage.TRANSCRIBE).message


@needs_ffmpeg
def test_timing_edit_does_not_retranslate_and_translation_follows(done_job, settings, fake_ollama):
    store, job = done_job
    n = len(fake_ollama.requests)
    t = docs.load_transcript(job)
    t.segments[0].end = 1.5  # solo tiempos
    docs.save_transcript_edits(job, t)
    assert Pipeline(store.load(job.id), settings).run()
    assert len(fake_ollama.requests) == n
    srt = next(store.load(job.id).outputs_dir.glob("*.en.srt")).read_text(encoding="utf-8-sig")
    assert "00:00:00,000 --> 00:00:01,500" in srt


# --- Editor -------------------------------------------------------------------


@needs_ffmpeg
def test_editor_undo_redo(editor):
    from mis.ui.segment_editor import COL_TR

    item = editor.model.item(0, COL_TR)
    original = item.text()
    item.setText("Texto corregido")
    assert editor.has_unsaved() and editor.undo.canUndo()
    editor.undo.undo()
    assert editor.model.item(0, COL_TR).text() == original
    editor.undo.redo()
    assert editor.model.item(0, COL_TR).text() == "Texto corregido"


@needs_ffmpeg
def test_editor_replace_all_is_undoable(editor):
    from mis.ui.segment_editor import COL_TR

    editor.search.setText("[en]")
    editor.replace_with.setText("")
    editor.replace_scope.setCurrentIndex(0)  # traducción
    n = editor.replace_all()
    assert n == 3
    assert not editor.model.item(0, COL_TR).text().startswith("[EN]")
    editor.undo.undo()
    assert editor.model.item(0, COL_TR).text().startswith("[EN]")


@needs_ffmpeg
def test_editor_time_tools_and_save(editor, done_job):
    from mis.ui.segment_editor import COL_END, COL_START

    store, job = done_job
    editor.table.selectRow(1)
    editor.table.setCurrentIndex(editor.model.index(1, 2))
    editor.player._duration = 6.0
    editor.player.seek(3.25)
    editor.set_time_now(COL_END)
    assert editor.model.item(1, COL_END).text() == "00:03,250"
    editor.shift_selected(0.1)
    assert editor.model.item(1, COL_START).text() == "00:02,100"
    editor.undo.undo()  # deshace el desplazamiento completo (macro)
    assert editor.model.item(1, COL_START).text() == "00:02,000"
    assert editor.save()
    edited = docs.load_transcript(store.load(job.id))
    assert edited.segments[1].end == pytest.approx(3.25)


@needs_ffmpeg
def test_editor_click_seeks_and_overlay_text(editor):
    from mis.ui.segment_editor import COL_ORIG

    editor.player._duration = 6.0
    editor._row_clicked(editor.model.index(2, COL_ORIG))
    assert editor.player.position == pytest.approx(4.0)
    assert editor.player.current_text().startswith("[EN] Gracias")
    editor.show_lang.setCurrentIndex(1)  # original
    assert editor.player.current_text().startswith("Gracias")
    editor._on_position(2.5)
    assert editor._current_row == 1


def test_cues_lookup():
    from mis.ui.player import Cues

    c = Cues([(5, 6, "b"), (0, 2, "a")])
    assert c.text_at(1) == "a" and c.text_at(3) == "" and c.text_at(5.5) == "b" and c.index_at(9) == -1


@needs_ffmpeg
def test_player_loads_real_video(qtbot, sample_video):
    from mis.ui.player import HAS_MULTIMEDIA, Player

    if not HAS_MULTIMEDIA:
        pytest.skip("QtMultimedia no disponible")
    p = Player()
    qtbot.addWidget(p)
    p.load(sample_video)
    qtbot.waitUntil(lambda: p._duration > 5, timeout=10000)
    assert p.play_btn.isEnabled()
    p.load(None)
    assert not p.play_btn.isEnabled()


# --- Cola persistente --------------------------------------------------------


@needs_ffmpeg
def test_queue_resumes_after_restart(qtbot, settings, sample_video, fake_whisper, monkeypatch):
    from mis.jobs.queue import JobQueue
    from mis.ui.main_window import MainWindow

    monkeypatch.setenv("FAKE_WHISPER_SLOW", "2")
    store = JobStore(settings.resolved_workspace())
    j1 = store.create(SourceKind.FILE, str(sample_video), JobOptions(source_language="es"))
    j2 = store.create(SourceKind.FILE, str(sample_video), JobOptions(source_language="es"))
    q = JobQueue(store, lambda: settings)
    q2 = None
    try:
        q.enqueue(j1.id)
        q.enqueue(j2.id)
        qtbot.waitUntil(lambda: store.load(j1.id).current_stage == "transcribe", timeout=20000)
        q.shutdown()  # se cierra la aplicación a mitad
        assert store.load(j1.id).status == JobStatus.QUEUED.value
        assert store.load(j2.id).status == JobStatus.QUEUED.value

        monkeypatch.delenv("FAKE_WHISPER_SLOW")
        q2 = JobQueue(store, lambda: settings)
        w = MainWindow(settings, store, q2, run_diagnostics=False, start_module="media")
        qtbot.addWidget(w)
        assert "Reanudando 2" in w.status_label.text()
        qtbot.waitUntil(lambda: store.load(j2.id).status == JobStatus.COMPLETED.value, timeout=60000)
        assert store.load(j1.id).status == JobStatus.COMPLETED.value
    finally:  # una prueba fallida no debe dejar hilos vivos que bloqueen la salida
        q.shutdown()
        if q2 is not None:
            q2.shutdown()


# --- Diálogos e identidad visual ---------------------------------------------


def test_edit_options_dialog_keeps_source(qtbot, settings, tmp_path):
    from mis.jobs.model import Job
    from mis.ui.new_job_dialog import NewJobDialog

    job = Job("x", "Charla", "file", str(tmp_path / "a.mp4"),
              JobOptions(source_language="ca", target_languages=["es"], video_outputs=["soft"]))
    dlg = NewJobDialog(settings, edit_job=job)
    qtbot.addWidget(dlg)
    assert dlg.lang.currentData() == "ca" and dlg.target_checks["es"].isChecked()
    assert dlg.ok_btn.text() == "Guardar y procesar"
    dlg.target_checks["en"].setChecked(True)
    dlg._accept()
    assert dlg.result_options.target_languages == ["es", "en"]
    assert dlg.result_sources == [(SourceKind.FILE, str(tmp_path / "a.mp4"))]


def test_logo_assets(qtbot):
    from mis.ui.theme import ASSETS, app_icon, logo_pixmap

    for name in ("logo.svg", "app.ico", "logo-256.png"):
        assert (ASSETS / name).exists()
    assert not app_icon().isNull()
    pm = logo_pixmap(48)
    assert not pm.isNull() and pm.width() >= 48


def test_style_preview_renders(qtbot, settings):
    from PySide6.QtGui import QImage

    from mis.ui.settings_dialog import SettingsDialog

    from mis.ui.settings_dialog import StylePreview

    dlg = SettingsDialog(settings)
    qtbot.addWidget(dlg)
    preview = StylePreview(dlg._style_settings)
    qtbot.addWidget(preview)
    preview.setFixedSize(480, 270)
    img = QImage(480, 270, QImage.Format.Format_ARGB32)
    img.fill(0)
    preview.render(img)

    def whites(y0, y1):
        return sum(1 for x in range(0, 480, 2) for y in range(y0, y1, 2)
                   if img.pixelColor(x, y).alpha() == 255 and img.pixelColor(x, y).lightness() > 245)

    # El texto blanco con contorno negro aparece en el tercio inferior, no arriba.
    assert whites(180, 270) > 50 and whites(0, 90) == 0
    dlg.box.setChecked(True)
    assert dlg._style_settings().burn_box_background
