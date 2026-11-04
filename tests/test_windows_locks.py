"""Bloqueos transitorios de archivos propios de Windows (simulados).

En Windows, reemplazar ``manifest.json`` mientras la interfaz lo lee falla con
PermissionError. Este fallo dejó un trabajo real «Preparando audio» indefinidamente.
"""

import os

import pytest

from mis.core import config
from mis.jobs.model import JobOptions, JobStatus, SourceKind, Stage
from mis.jobs.pipeline import Pipeline
from mis.jobs.store import JobStore


def flaky_replace(times: int):
    real = os.replace
    state = {"left": times}

    def fake(src, dst):
        if state["left"] > 0:
            state["left"] -= 1
            raise PermissionError(5, "Acceso denegado", str(dst))
        return real(src, dst)

    return fake, state


def test_atomic_write_retries_transient_lock(tmp_path, monkeypatch):
    fake, state = flaky_replace(4)
    monkeypatch.setattr(config.os, "replace", fake)
    p = tmp_path / "manifest.json"
    config.atomic_write_text(p, '{"ok": 1}')
    assert p.read_text() == '{"ok": 1}' and state["left"] == 0
    assert not list(tmp_path.glob(".tmp-*"))


def test_permanent_lock_raises_and_cleans_tmp(tmp_path, monkeypatch):
    fake, _ = flaky_replace(10_000)
    monkeypatch.setattr(config.os, "replace", fake)
    with pytest.raises(PermissionError):
        config.replace_with_retry(tmp_path / "a", tmp_path / "b", timeout=0.2)


def test_read_retries_transient_lock(tmp_path, monkeypatch):
    p = tmp_path / "m.json"
    p.write_text("{}", encoding="utf-8")
    real = type(p).read_text
    calls = {"n": 0}

    def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(32, "En uso")
        return real(self, *a, **k)

    monkeypatch.setattr(type(p), "read_text", flaky)
    assert config.read_text_with_retry(p) == "{}"


def test_stage_start_lock_still_ends_in_error_state(settings, tmp_path, monkeypatch):
    """Reproduce el caso real: falla el guardado al iniciar una etapa y el
    trabajo debe terminar en «Error», no quedarse «en curso»."""
    srt = tmp_path / "s.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHola\n", encoding="utf-8")
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.SUBTITLES, str(srt), JobOptions())
    pipe = Pipeline(job, settings)
    real_set = pipe._set_stage

    from mis.jobs.model import Job

    real_save = Job.save
    locks = {"left": 0}

    def flaky_save(self):
        # El bloqueo persiste unos instantes: también falla el primer guardado del error.
        if locks["left"] > 0:
            locks["left"] -= 1
            raise PermissionError(5, "Acceso denegado", "manifest.json")
        return real_save(self)

    def failing_set(stage, state, message="", key=None):
        if stage == Stage.TRANSCRIBE and state.value == "running":
            locks["left"] = 1
            raise PermissionError(5, "Acceso denegado", "manifest.json")
        return real_set(stage, state, message, key)

    monkeypatch.setattr(Job, "save", flaky_save)
    monkeypatch.setattr(pipe, "_set_stage", failing_set)
    assert not pipe.run()
    job = store.load(job.id)
    assert job.status == JobStatus.ERROR.value
    assert job.error["stage"] == "transcribe"
    assert job.stage(Stage.TRANSCRIBE).state == "error"


def test_queue_marks_job_failed_if_pipeline_crashes(qtbot, settings, monkeypatch):
    from mis.jobs import queue as qmod

    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.URL, "https://youtu.be/x", JobOptions())

    class Boom:
        def __init__(self, job, *a, **k):
            self.job = job

        def run(self):
            self.job.status = JobStatus.RUNNING.value
            self.job.current_stage = "audio"
            self.job.save()
            raise RuntimeError("fallo imprevisto")

    monkeypatch.setattr(qmod, "Pipeline", Boom)
    q = qmod.JobQueue(store, lambda: settings)
    try:
        with qtbot.waitSignal(q.finished, timeout=10000):
            q.enqueue(job.id)
        again = store.load(job.id)
        assert again.status == JobStatus.ERROR.value
        assert "inesperado" in again.error["message"]
    finally:
        q.shutdown()
