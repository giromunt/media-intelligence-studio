"""Pruebas de la interfaz con pytest-qt (sin pantalla: QT_QPA_PLATFORM=offscreen)."""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402

from conftest import needs_ffmpeg  # noqa: E402
from mis.jobs import documents as docs  # noqa: E402
from mis.jobs.model import JobOptions, JobStatus, SourceKind  # noqa: E402
from mis.jobs.queue import JobQueue  # noqa: E402
from mis.jobs.store import JobStore  # noqa: E402


@pytest.fixture
def window(qtbot, settings):
    from mis.ui.main_window import MainWindow
    from mis.ui.theme import apply_theme
    from PySide6.QtWidgets import QApplication

    apply_theme(QApplication.instance())
    store = JobStore(settings.resolved_workspace())
    queue = JobQueue(store, lambda: settings)
    w = MainWindow(settings, store, queue, run_diagnostics=False, start_module="media")
    qtbot.addWidget(w)
    w.show()
    yield w
    queue.shutdown()


def test_empty_state(window):
    assert window.list.count() == 0
    assert window.view.stack.currentIndex() == 0


def test_new_job_dialog_builds_options(qtbot, settings, tmp_path):
    from mis.ui.new_job_dialog import NewJobDialog

    f = tmp_path / "Reunión de equipo.mp4"
    f.write_bytes(b"x")
    dlg = NewJobDialog(settings, [str(f), "https://youtu.be/abc", "https://x.com/u/status/1"])
    qtbot.addWidget(dlg)
    assert dlg.sources.count() == 3
    assert "3 trabajos" in dlg.ok_btn.text()
    assert not dlg.use_subs.isEnabled()  # solo con un único medio
    dlg.lang.setCurrentIndex(dlg.lang.findData("es"))
    dlg.target_checks["en"].setChecked(True)
    dlg.video_checks["soft"].setChecked(True)
    dlg.video_checks["burn"].setChecked(True)
    dlg._accept()
    o = dlg.result_options
    assert o.source_language == "es" and o.target_languages == ["en"] and o.video_outputs == ["soft", "burn"]
    assert [k.value for k, _ in dlg.result_sources] == ["file", "url", "url"]


def test_new_job_rejects_invalid_url(qtbot, settings, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from mis.ui.new_job_dialog import NewJobDialog

    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    dlg = NewJobDialog(settings, ["https://"])
    qtbot.addWidget(dlg)
    assert dlg.sources.count() == 0 and warned


def test_settings_dialog_blocks_remote_ai(qtbot, settings, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from mis.ui.settings_dialog import SettingsDialog

    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    dlg = SettingsDialog(settings)
    qtbot.addWidget(dlg)
    dlg.ollama_url.setText("https://api.openai.com")
    dlg._save()
    assert warned and dlg.result() != dlg.DialogCode.Accepted
    dlg.ollama_url.setText("http://127.0.0.1:11434")
    dlg.max_chars.setValue(38)
    dlg._save()
    assert dlg.settings.max_line_chars == 38


@needs_ffmpeg
def test_queue_runs_two_jobs_and_edits(qtbot, window, settings, sample_video, fake_whisper, fake_ollama, tmp_path):
    srt = tmp_path / "otro.en.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    j1 = window.store.create(SourceKind.FILE, str(sample_video), JobOptions(source_language="es", target_languages=["en"]))
    j2 = window.store.create(SourceKind.SUBTITLES, str(srt), JobOptions(target_languages=["es"]))
    window.reload_jobs(select=j1.id)
    finished = []
    window.queue.finished.connect(lambda jid, ok: finished.append((jid, ok)))
    window.run_job(j1.id)
    window.run_job(j2.id)
    qtbot.waitUntil(lambda: len(finished) == 2, timeout=60000)
    assert all(ok for _, ok in finished)
    assert [jid for jid, _ in finished] == [j1.id, j2.id]  # secuenciales, en orden
    assert window.jobs[j1.id].status == JobStatus.COMPLETED.value

    # El detalle muestra los segmentos con su traducción y permite corregirlos.
    window.list.setCurrentItem(window.rows[j1.id][0])
    ed = window.view.editor
    assert ed.model.rowCount() == 3
    assert not ed.table.isColumnHidden(3)
    ed.model.item(0, 3).setText("Hello, everyone (corregido)")
    assert ed.has_unsaved()
    assert ed.save()
    assert docs.load_translation(window.store.load(j1.id), "en").segments[0].text == "Hello, everyone (corregido)"
    assert window.view.files.count() > 0


@needs_ffmpeg
def test_jobs_survive_restart(qtbot, settings, sample_video):
    from mis.ui.main_window import MainWindow

    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video), JobOptions())
    job.status = JobStatus.RUNNING.value
    job.save()
    settings.resume_queue_on_start = False
    queue = JobQueue(store, lambda: settings)
    w = MainWindow(settings, store, queue, run_diagnostics=False, start_module="media")
    qtbot.addWidget(w)
    assert w.jobs[job.id].status == JobStatus.INTERRUPTED.value
    assert "interrumpidos" in w.status_label.text()
    assert w.view.run_btn.text() == "Reanudar"
    queue.shutdown()
