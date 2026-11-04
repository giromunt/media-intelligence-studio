import json
import shutil
import threading
from pathlib import Path

import pytest

from conftest import make_video, needs_ffmpeg
from mis.core.cancel import CancelToken
from mis.engines import ffmpeg as ff
from mis.jobs import documents as docs
from mis.jobs.model import JobOptions, JobStatus, SourceKind, Stage, StageState
from mis.jobs.pipeline import Pipeline
from mis.jobs.store import JobStore, classify_path
from mis.subtitles.model import Segment


class Recorder:
    def __init__(self):
        self.stages, self.segments, self.logs, self.progress_events = [], [], [], []

    def stage(self, job, stage, state, message=""):
        self.stages.append((stage.value, state.value, message))

    def progress(self, job, fraction, text):
        self.progress_events.append((fraction, text))

    def log(self, job, message):
        self.logs.append(message)

    def segment(self, job, segment):
        self.segments.append(segment)


def outputs(job, kind=None):
    return sorted(Path(o.path).name for o in job.outputs if kind is None or o.kind == kind)


@needs_ffmpeg
def test_full_pipeline_local_video(sample_video, settings, fake_whisper, fake_ollama):
    store = JobStore(settings.resolved_workspace())
    opts = JobOptions(source_language="es", whisper_model="medium", target_languages=["en", "es"],
                      formats=["txt", "srt", "vtt", "json"], video_outputs=["soft", "burn"])
    job = store.create(SourceKind.FILE, str(sample_video), opts)
    rec = Recorder()
    assert Pipeline(job, settings, rec).run(), job.error
    job = store.load(job.id)
    assert job.status == JobStatus.COMPLETED.value
    assert len(rec.segments) == 3  # segmentos en directo
    stem = "Vídeo de prueba ñ 'comillas'"
    assert f"{stem}.es.srt" in outputs(job) and f"{stem}.en.vtt" in outputs(job)
    assert f"{stem}.es.txt" in outputs(job) and f"{stem}.en.json" in outputs(job)
    assert outputs(job, "mp4") == [f"{stem}.pistas.mp4", f"{stem}.subtitulado-en.mp4"]
    # Archivos válidos y verificables
    srt_en = (job.outputs_dir / f"{stem}.en.srt").read_text(encoding="utf-8-sig")
    assert "00:00:00,000 --> 00:00:02,000" in srt_en and "[EN] Hola a todos" in srt_en
    t = ff.FFmpegTools.from_settings(settings)
    soft = [s for s in ff.list_streams(t, job.outputs_dir / f"{stem}.pistas.mp4") if s["codec_type"] == "subtitle"]
    assert [s["tags"]["language"] for s in soft] == ["eng", "spa"]
    assert ff.probe(t, job.outputs_dir / f"{stem}.subtitulado-en.mp4")["has_video"]
    # Metadatos de reproducibilidad
    assert job.engines["whisper"]["model"] == "medium"
    assert job.engines["translation"]["model"] == "gemma3:4b"
    assert (job.dir / "job.log").read_text(encoding="utf-8")
    # El original nunca se modifica ni se copia por defecto
    assert job.media_path == str(sample_video.resolve())


@needs_ffmpeg
def test_rerun_reuses_completed_stages(sample_video, settings, fake_whisper, fake_ollama):
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video),
                       JobOptions(source_language="es", target_languages=["en"], video_outputs=["soft"]))
    assert Pipeline(job, settings).run()
    n_requests = len(fake_ollama.requests)
    rec = Recorder()
    job = store.load(job.id)
    assert Pipeline(job, settings, rec).run()
    done_msgs = {s: m for s, st, m in rec.stages if st == "done"}
    assert "Reutilizado" in done_msgs["acquire"]
    assert "Reutilizado" in done_msgs["audio"]
    assert "Reutilizado" in done_msgs["transcribe"]
    assert "Reutilizado" in done_msgs["translate"]
    assert "Reutilizado" in done_msgs["video"]
    assert len(fake_ollama.requests) == n_requests  # no se vuelve a traducir

    # Añadir un idioma solo traduce ese idioma; no se vuelve a transcribir.
    job = store.load(job.id)
    job.options.target_languages = ["en", "ca"]
    job.save()
    rec = Recorder()
    assert Pipeline(job, settings, rec).run()
    langs = {json.loads(r["messages"][1]["content"])["items"][0]["text"] for r in fake_ollama.requests[n_requests:]}
    assert all("Hola" in t or "Hoy" in t or "Gracias" in t for t in langs)
    assert len(fake_ollama.requests) > n_requests
    assert "into Catalan" in fake_ollama.requests[-1]["messages"][0]["content"]
    assert any(s == "transcribe" and "Reutilizado" in m for s, st, m in rec.stages)


@needs_ffmpeg
def test_edits_are_separate_and_used_in_exports(sample_video, settings, fake_whisper, fake_ollama):
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video),
                       JobOptions(source_language="es", target_languages=["en"], formats=["srt"]))
    assert Pipeline(job, settings).run()
    job = store.load(job.id)
    tr = docs.load_translation(job, "en")
    tr.segments[0].text = "Hello everyone, welcome (revisado)."
    docs.save_translation_edits(job, "en", tr)
    assert docs.load_translation(job, "en", edited=False).segments[0].text.startswith("[EN]")  # original intacto
    assert Pipeline(job, settings).run()
    job = store.load(job.id)
    srt = next(job.outputs_dir.glob("*.en.srt")).read_text(encoding="utf-8-sig")
    assert "(revisado)" in srt

    # Corregir la transcripción invalida la traducción, pero las correcciones previas se apartan, no se borran.
    t = docs.load_transcript(job)
    t.segments[1].text = "Hoy hablamos de 4 temas."
    docs.save_transcript_edits(job, t)
    assert Pipeline(job, settings).run()
    baks = list((job.work_dir / "translations").glob("en.edited.*.bak.json"))
    assert len(baks) == 1
    assert "4 temas" in docs.load_translation(store.load(job.id), "en").segments[1].text


@needs_ffmpeg
def test_existing_subtitles_skip_whisper(sample_video, settings, fake_ollama, tmp_path):
    vtt = tmp_path / "subs existentes.en.vtt"
    vtt.write_text("WEBVTT\n\n00:00.500 --> 00:02.000\nGood morning\n\n00:02.500 --> 00:04.000\nSecond line\n",
                   encoding="utf-8")
    store = JobStore(settings.resolved_workspace())
    settings.whisper_python = "/no/existe/python"  # demostrar que Whisper no se usa
    job = store.create(SourceKind.FILE, str(sample_video),
                       JobOptions(target_languages=["es"], subtitle_path=str(vtt), video_outputs=["burn"]))
    assert Pipeline(job, settings).run(), job.error
    job = store.load(job.id)
    assert job.stage(Stage.AUDIO).state == StageState.SKIPPED.value
    assert job.detected_language == "en"
    assert any(Path(o.path).name.endswith(".es.srt") for o in job.outputs)
    assert any(o.variant == "burned" for o in job.outputs)


def test_subtitle_only_job(settings, fake_ollama, tmp_path):
    srt = tmp_path / "solo.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello there\n", encoding="utf-8")
    store = JobStore(settings.resolved_workspace())
    assert classify_path(srt) == SourceKind.SUBTITLES
    job = store.create(SourceKind.SUBTITLES, str(srt),
                       JobOptions(source_language="en", target_languages=["es"], video_outputs=["soft", "burn"]))
    assert Pipeline(job, settings).run(), job.error
    job = store.load(job.id)
    assert job.stage(Stage.VIDEO).state == StageState.SKIPPED.value
    assert sorted(Path(o.path).name for o in job.outputs) == [
        "solo.en.srt", "solo.en.txt", "solo.en.vtt", "solo.es.srt", "solo.es.txt", "solo.es.vtt",
    ]


@needs_ffmpeg
def test_audio_only_source(settings, fake_whisper, tmp_path):
    mp3 = make_video(tmp_path / "entrevista.mp3", 4, with_video=False)
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(mp3), JobOptions(source_language="es", video_outputs=["burn"]))
    assert Pipeline(job, settings).run(), job.error
    job = store.load(job.id)
    assert job.stage(Stage.VIDEO).message == "La fuente es solo audio"


def test_missing_source_file_is_explained(settings, tmp_path):
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(tmp_path / "no-existe.mp4"), JobOptions())
    assert not Pipeline(job, settings).run()
    job = store.load(job.id)
    assert job.status == JobStatus.ERROR.value
    assert "ya no existe" in job.error["message"]
    assert job.error["stage"] == "acquire"


@needs_ffmpeg
def test_missing_ffmpeg_does_not_crash(sample_video, settings, monkeypatch):
    from mis.engines import tools

    monkeypatch.setattr(tools, "find_ffmpeg", lambda s: None)
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video), JobOptions())
    assert not Pipeline(job, settings).run()
    assert "FFmpeg" in store.load(job.id).error["message"]


@needs_ffmpeg
def test_ollama_down_is_explained(sample_video, settings, fake_whisper):
    settings.ollama_url = "http://127.0.0.1:9"
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video), JobOptions(source_language="es", target_languages=["en"]))
    assert not Pipeline(job, settings).run()
    job = store.load(job.id)
    assert "Ollama" in job.error["message"] and job.error["stage"] == "translate"
    # La transcripción quedó hecha y se reutilizará al reintentar.
    assert job.stage(Stage.TRANSCRIBE).state == StageState.DONE.value


@needs_ffmpeg
def test_cancel_and_resume(sample_video, settings, fake_whisper, monkeypatch):
    monkeypatch.setenv("FAKE_WHISPER_SLOW", "1.5")
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video), JobOptions(source_language="es"))
    token = CancelToken()
    rec = Recorder()
    timer = threading.Timer(4.0, token.cancel)
    timer.start()
    assert not Pipeline(job, settings, rec, token).run()
    job = store.load(job.id)
    assert job.status == JobStatus.CANCELLED.value
    partial = job.work_dir / "transcript.partial.jsonl"
    assert partial.exists() and len(partial.read_text().splitlines()) >= 2  # cabecera + ≥1 segmento
    monkeypatch.delenv("FAKE_WHISPER_SLOW")
    rec = Recorder()
    assert Pipeline(job, settings, rec).run()
    assert not partial.exists()
    assert len(docs.load_transcript(store.load(job.id)).segments) == 3


def test_store_recovers_interrupted_jobs(settings):
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.URL, "https://youtu.be/x", JobOptions())
    job.status = JobStatus.RUNNING.value
    job.stage(Stage.ACQUIRE).state = "running"
    job.save()
    rec = store.recover_interrupted()
    assert [j.id for j in rec] == [job.id]
    again = store.load(job.id)
    assert again.status == JobStatus.INTERRUPTED.value and again.stage(Stage.ACQUIRE).state == "pending"
    trash = store.move_to_trash(again)
    assert trash.exists() and store.list() == []


def test_effective_targets_skip_source_language():
    from mis.jobs.model import Job

    j = Job("id", "t", "file", "x", JobOptions(source_language="es", target_languages=["es", "en", "en", "ca"]))
    assert j.effective_targets() == ["en", "ca"]
