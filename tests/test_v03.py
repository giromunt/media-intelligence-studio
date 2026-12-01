"""v0.3: modo «solo vídeo o audio», elección de formato y recorte."""

import sys

import pytest

from conftest import make_video, needs_ffmpeg
from mis.engines import ffmpeg as ff
from mis.jobs.model import JobOptions, JobStatus, SourceKind, Stage, StageState
from mis.jobs.pipeline import Pipeline
from mis.jobs.store import JobStore


def run(settings, source, kind=SourceKind.FILE, **opts):
    store = JobStore(settings.resolved_workspace())
    job = store.create(kind, str(source), JobOptions(**opts))
    ok = Pipeline(job, settings).run()
    return ok, store.load(job.id)


def streams(settings, path):
    t = ff.FFmpegTools.from_settings(settings)
    return {s["codec_type"]: s for s in ff.list_streams(t, path)}, ff.probe(t, path)


def only_output(job):
    vids = [o for o in job.outputs if o.variant in ("plain", "soft", "burned")]
    assert len(vids) == 1, job.outputs
    return job.path(vids[0].path)


# --- Solo vídeo o audio ---------------------------------------------------------


@needs_ffmpeg
@pytest.mark.parametrize(
    "fmt,vcodec,acodec",
    [("mp4", "h264", "aac"), ("mkv", "h264", "aac"), ("mov", "h264", "aac"), ("webm", "vp9", "opus"),
     ("mp3", None, "mp3"), ("m4a", None, "aac"), ("wav", None, "pcm_s16le")],
)
def test_media_only_formats(settings, sample_video, fmt, vcodec, acodec):
    ok, job = run(settings, sample_video, mode="media", output_format=fmt)
    assert ok, job.error
    out = only_output(job)
    assert out.suffix == f".{fmt}"
    st, info = streams(settings, out)
    assert (st.get("video") or {}).get("codec_name") == vcodec
    assert st["audio"]["codec_name"] == acodec
    assert info["duration"] == pytest.approx(6.0, abs=0.3)
    # Sin transcripción ni subtítulos
    assert job.stage(Stage.TRANSCRIBE).state == StageState.SKIPPED.value
    assert not (job.work_dir / "audio.wav").exists()
    assert all(o.variant == "plain" for o in job.outputs)


@needs_ffmpeg
def test_media_only_mp4_is_copied_without_reencoding(settings, sample_video):
    ok, job = run(settings, sample_video, mode="media", output_format="mp4")
    st_out, _ = streams(settings, only_output(job))
    st_in, _ = streams(settings, sample_video)
    assert st_out["video"].get("bit_rate") == st_in["video"].get("bit_rate")
    assert "sin recodificar" in (job.dir / "job.log").read_text(encoding="utf-8")


@needs_ffmpeg
def test_audio_source_cannot_become_video(settings, tmp_path):
    mp3 = make_video(tmp_path / "podcast.mp3", 3, with_video=False)
    ok, job = run(settings, mp3, mode="media", output_format="mp4")
    assert not ok and "solo audio" in job.error["message"]
    ok, job = run(settings, mp3, mode="media", output_format="wav")
    assert ok, job.error


# --- Recorte ------------------------------------------------------------------


@needs_ffmpeg
def test_exact_trim(settings, sample_video):
    ok, job = run(settings, sample_video, mode="media", output_format="mp4", trim_start=1.0, trim_end=4.0)
    assert ok, job.error
    out = only_output(job)
    assert "recorte 00m01s-00m04s" in out.name
    _st, info = streams(settings, out)
    assert info["duration"] == pytest.approx(3.0, abs=0.15)
    assert job.clip_info()["start"] == 1.0 and job.clip_info()["end"] == 4.0
    assert "exacto" in job.stage(Stage.CLIP).message


@needs_ffmpeg
def test_fast_trim_copies_streams(settings, tmp_path):
    import subprocess

    src = tmp_path / "gop1s.mp4"  # un fotograma clave por segundo
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=6",
                    "-f", "lavfi", "-i", "sine=duration=6", "-c:v", "libx264", "-g", "25", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(src)], check=True)
    ok, job = run(settings, src, mode="media", output_format="mkv", trim_start=2.3, trim_exact=False)
    assert ok, job.error
    clip = job.work_media()
    assert clip.name == "clip.mp4"  # mismo contenedor que el original, sin recodificar
    st, info = streams(settings, only_output(job))
    assert st["video"]["codec_name"] == "h264"
    assert 3.5 <= info["duration"] <= 4.2  # empieza en el fotograma clave anterior (2 s), no a los 2,3 s


@needs_ffmpeg
def test_trim_out_of_range_is_explained(settings, sample_video):
    ok, job = run(settings, sample_video, mode="media", trim_start=30.0)
    assert not ok and "después del final" in job.error["message"] and job.error["stage"] == "clip"


@needs_ffmpeg
def test_trim_with_subtitles_transcribes_only_the_clip(settings, sample_video, fake_whisper, fake_ollama):
    ok, job = run(settings, sample_video, source_language="es", target_languages=["en"], formats=["srt"],
                  video_outputs=["plain", "soft"], trim_start=1.0, trim_end=5.0)
    assert ok, job.error
    import wave

    with wave.open(str(job.work_dir / "audio.wav")) as w:
        assert w.getnframes() / w.getframerate() == pytest.approx(4.0, abs=0.1)
    names = sorted(o.variant for o in job.outputs if o.kind == "mp4")
    assert names == ["plain", "soft"]


@needs_ffmpeg
def test_changing_trim_reuses_download_and_redoes_clip(settings, sample_video):
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video), JobOptions(mode="media", trim_start=1.0, trim_end=3.0))
    assert Pipeline(job, settings).run()
    job = store.load(job.id)
    job.options.trim_end = 5.0
    job.save()
    assert Pipeline(job, settings).run()
    job = store.load(job.id)
    assert "Reutilizado" in job.stage(Stage.ACQUIRE).message
    assert job.clip_info()["end"] == 5.0
    _st, info = streams(settings, only_output(job))
    assert info["duration"] == pytest.approx(4.0, abs=0.15)
    # Quitar el recorte vuelve al vídeo completo
    job.options.trim_start = job.options.trim_end = None
    job.save()
    assert Pipeline(job, settings).run()
    job = store.load(job.id)
    assert job.clip_info() == {} and job.stage(Stage.CLIP).state == StageState.SKIPPED.value


@needs_ffmpeg
def test_url_section_download(settings, sample_video, tmp_path, monkeypatch):
    """Con un enlace y recorte, yt-dlp descarga solo el tramo y no se vuelve a cortar."""
    from mis.engines import downloader as dl

    log = tmp_path / "args.txt"
    script = tmp_path / "fake_ytdlp.py"
    script.write_text(
        "import json, sys, subprocess, os\n"
        "args = sys.argv[1:]\n"
        f"open({str(log)!r}, 'a').write(' '.join(args) + '\\n')\n"
        "if '--dump-single-json' in args:\n"
        "    print(json.dumps({'id': 'x', 'title': 'Charla larga', 'duration': 6})); sys.exit(0)\n"
        "tmpl = args[args.index('-o') + 1].replace('%(title).80B', 'Charla larga').replace('%(id)s', 'x').replace('%(ext)s', 'mp4')\n"
        "subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-ss', '2', '-i', os.environ['SRC'], '-t', '3', tmpl], check=True)\n"
        "print('MISFILE|' + tmpl)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(dl.tools, "ytdlp_command", lambda s: [sys.executable, str(script)])
    monkeypatch.setenv("SRC", str(sample_video))
    ok, job = run(settings, "https://www.youtube.com/watch?v=x", SourceKind.URL, mode="media",
                  output_format="mp4", trim_start=2.0, trim_end=5.0)
    assert ok, job.error
    args = log.read_text()
    assert "--download-sections *2.000-5.000" in args and "--force-keyframes-at-cuts" in args
    assert job.section() == (2.0, 5.0)
    assert "tramo descargado directamente" in job.stage(Stage.CLIP).message
    assert job.player_offset() == 0.0 and job.media_offset() == 2.0


def test_old_manifest_options_are_migrated():
    o = JobOptions.from_dict({"video_mode": "both", "soft_container": "mkv", "target_languages": ["en"]})
    assert o.video_outputs == ["soft", "burn"] and o.output_format == "mkv" and o.mode == "subtitles"
    assert JobOptions.from_dict({"video_mode": "none"}).video_outputs == []


def test_parse_clock_input():
    from mis.subtitles.formats import parse_clock_input

    assert parse_clock_input("1:23,5") == 83.5
    assert parse_clock_input("01:02:03") == 3723
    assert parse_clock_input("") is None
    for bad in ("1:75", "abc", "-3", "1::2"):
        with pytest.raises(ValueError):
            parse_clock_input(bad)


# --- Interfaz -------------------------------------------------------------------


def test_dialog_media_mode(qtbot, settings, tmp_path):
    from mis.ui.new_job_dialog import NewJobDialog

    f = tmp_path / "vídeo.mp4"
    f.write_bytes(b"x")
    dlg = NewJobDialog(settings, [str(f), "https://youtu.be/abc"])
    qtbot.addWidget(dlg)
    dlg.mode_buttons["media"].setChecked(True)
    assert dlg.sub_panel.isHidden()
    assert dlg.format.findData("mp3") >= 0
    dlg.format.setCurrentIndex(dlg.format.findData("webm"))
    dlg.trim.setChecked(True)
    dlg.trim_from.setText("0:10")
    dlg.trim_to.setText("1:05,5")
    dlg.cut_fast.setChecked(True)
    dlg._accept()
    o = dlg.result_options
    assert (o.mode, o.output_format, o.trim_start, o.trim_end, o.trim_exact) == ("media", "webm", 10.0, 65.5, False)
    # Al volver al modo subtítulos no se ofrecen formatos de audio
    dlg2 = NewJobDialog(settings, [str(f)])
    qtbot.addWidget(dlg2)
    dlg2.mode_buttons["subtitles"].setChecked(True)
    assert dlg2.format.findData("mp3") == -1


def test_dialog_rejects_bad_trim(qtbot, settings, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from mis.ui.new_job_dialog import NewJobDialog

    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x")
    dlg = NewJobDialog(settings, [str(f)])
    qtbot.addWidget(dlg)
    dlg.trim.setChecked(True)
    dlg.trim_from.setText("2:00")
    dlg.trim_to.setText("1:00")
    dlg._accept()
    assert warned and dlg.result_options is None


@needs_ffmpeg
def test_editor_trim_marks_and_apply(qtbot, settings, sample_video, monkeypatch):
    from mis.jobs.queue import JobQueue
    from mis.ui.main_window import MainWindow

    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, str(sample_video), JobOptions(mode="media", output_format="mp4"))
    assert Pipeline(job, settings).run()
    q = JobQueue(store, lambda: settings)
    try:
        w = MainWindow(settings, store, q, run_diagnostics=False, start_module="media")
        qtbot.addWidget(w)
        w.reload_jobs(select=job.id)
        ed = w.view.editor
        assert ed.right.isHidden()  # solo vídeo: sin tabla de subtítulos
        from PySide6.QtWidgets import QMessageBox

        monkeypatch_msgs = []
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: monkeypatch_msgs.append(a))
        if ed.player.media is not None:  # el backend real no debe pisar las posiciones simuladas
            ed.player.media.positionChanged.disconnect()
        ed.player._duration = 6.0
        ed.player.seek(1.5)
        ed.set_mark("in")
        ed.player.seek(4.5)
        ed.set_mark("out")
        assert ed.apply_trim_btn.isEnabled()
        assert ed.player.slider.range_ms == (1500, 4500)
        finished = []
        q.finished.connect(lambda jid, ok: finished.append(ok))
        ed.apply_trim_btn.click()
        qtbot.waitUntil(lambda: bool(finished), timeout=30000)
        job = store.load(job.id)
        assert finished == [True] and (job.options.trim_start, job.options.trim_end) == (1.5, 4.5)
        _st, info = streams(settings, only_output(job))
        assert info["duration"] == pytest.approx(3.0, abs=0.15)
        assert not ed.apply_trim_btn.isEnabled()  # ya aplicado
        assert not monkeypatch_msgs
    finally:
        q.shutdown()


@needs_ffmpeg
def test_cli_media_mode(settings, sample_video, capsys):
    from mis import cli
    from mis.core.config import save_settings

    save_settings(settings)
    assert cli.main(["process", str(sample_video), "--mode", "media", "--format", "mp3", "--start", "1", "--end", "3"]) == 0
    assert "recorte 00m01s-00m03s.mp3" in capsys.readouterr().out
