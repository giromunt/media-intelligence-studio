import json
import sys
import threading
from pathlib import Path

import pytest

from conftest import make_video, needs_ffmpeg
from mis.core.cancel import CancelToken
from mis.core.errors import CancelledError, DependencyError, DownloadError, NetworkPolicyError, TranscriptionError
from mis.engines import downloader as dl
from mis.engines import ffmpeg as ff
from mis.engines.transcriber import Transcriber, TranscriptionRequest
from mis.engines.translator import (
    FLAG_NUMBERS,
    OllamaClient,
    TranslationConfig,
    Translator,
    parse_glossary,
    quality_flags,
)
from mis.subtitles.model import Segment, SubtitleDocument

# ---------------------------------------------------------------------------
# FFmpeg
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_probe_and_extract_audio(sample_video, tmp_path, settings):
    t = ff.FFmpegTools.from_settings(settings)
    info = ff.probe(t, sample_video)
    assert info["has_video"] and info["has_audio"]
    assert info["duration"] == pytest.approx(6.0, abs=0.2)
    progress = []
    wav = ff.extract_audio(t, sample_video, tmp_path / "trabajo con espacios" / "audio.wav", info["duration"],
                           progress=lambda f, txt: progress.append(f))
    import wave

    with wave.open(str(wav)) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 16000, 2)
    assert progress and progress[-1] == 1.0


@needs_ffmpeg
def test_burn_and_soft_subtitles(sample_video, tmp_path, settings):
    t = ff.FFmpegTools.from_settings(settings)
    info = ff.probe(t, sample_video)
    out_dir = tmp_path / "salidas; ñ, 'raro' [1]"  # «:» no es válido en Windows; «;», «[» y «'» sí
    srt_es = tmp_path / "es.srt"
    srt_es.write_text("1\n00:00:00,500 --> 00:00:03,000\nHola, ¿qué tal? àéíòú\n", encoding="utf-8")
    srt_en = tmp_path / "en.srt"
    srt_en.write_text("1\n00:00:00,500 --> 00:00:03,000\nHello\n", encoding="utf-8")

    burned = ff.burn_subtitles(t, settings, sample_video, srt_es, out_dir / "quemado.mp4", info["duration"], info["audio_codec"])
    b_info = ff.probe(t, burned)
    assert b_info["has_video"] and b_info["duration"] == pytest.approx(6.0, abs=0.3)
    assert not (out_dir / ".burn_tmp").exists()

    soft = ff.mux_soft_subtitles(
        t, sample_video,
        [ff.SubtitleTrack(srt_en, "en", "Inglés", True), ff.SubtitleTrack(srt_es, "es", "Castellano")],
        out_dir / "pistas.mp4", info["duration"], info["video_codec"], info["audio_codec"], "mp4",
    )
    streams = ff.list_streams(t, soft)
    subs = [s for s in streams if s["codec_type"] == "subtitle"]
    assert [s["codec_name"] for s in subs] == ["mov_text", "mov_text"]
    assert [s["tags"]["language"] for s in subs] == ["eng", "spa"]
    assert subs[0]["disposition"]["default"] == 1
    # El vídeo se copia sin recodificar.
    v_in = [s for s in ff.list_streams(t, sample_video) if s["codec_type"] == "video"][0]
    v_out = [s for s in streams if s["codec_type"] == "video"][0]
    assert v_in["codec_name"] == v_out["codec_name"] and v_in.get("bit_rate") == v_out.get("bit_rate")

    mkv = ff.mux_soft_subtitles(t, sample_video, [ff.SubtitleTrack(srt_es, "es", "Castellano", True)],
                                out_dir / "pistas.mkv", info["duration"], info["video_codec"], info["audio_codec"], "mkv")
    assert [s["codec_name"] for s in ff.list_streams(t, mkv) if s["codec_type"] == "subtitle"] == ["subrip"]


def test_ass_force_style(settings):
    settings.burn_primary_color = "#FFCC00"
    style = ff.build_force_style(settings)
    assert "PrimaryColour=&H0000CCFF" in style
    assert "'" not in style


def test_missing_ffmpeg_is_explained(settings, monkeypatch):
    monkeypatch.setattr(ff.tools, "find_ffmpeg", lambda s: None)
    with pytest.raises(DependencyError) as exc:
        ff.FFmpegTools.from_settings(settings)
    assert "FFmpeg" in exc.value.message


# ---------------------------------------------------------------------------
# yt-dlp
# ---------------------------------------------------------------------------


def test_validate_url_and_site():
    assert dl.site_name("https://www.youtube.com/watch?v=abc") == "YouTube"
    assert dl.site_name("https://x.com/user/status/1") == "X"
    assert dl.site_name("https://vimeo.com/1") is None
    with pytest.raises(DownloadError):
        dl.validate_url("ftp://example.com/v")
    with pytest.raises(DownloadError):
        dl.validate_url("no es una url")


def test_parse_progress():
    parts: list[str] = []
    frac, text = dl.parse_progress("5242880|10485760|NA|1048576|5|137", parts)
    assert frac == pytest.approx(0.5)
    assert "5.0 MB de 10.0 MB" in text and "quedan 5 s" in text
    frac, text = dl.parse_progress("100|NA|400|NA|NA|251", parts)
    assert frac == pytest.approx(0.25) and "parte 2" in text and "estimado" in text
    assert dl.parse_progress("NA|NA|NA|NA|NA|NA")[0] is None


@pytest.mark.parametrize(
    "stderr,expected",
    [
        ("ERROR: [youtube] abc: Private video. Sign in if you've been granted access", "privado"),
        ("ERROR: [youtube] abc: Video unavailable", "no está disponible"),
        ("ERROR: Unsupported URL: https://example.com", "no reconoce"),
        ("ERROR: [twitter] 1: No video could be found in this tweet", "ningún vídeo"),
        ("ERROR: [youtube] abc: Sign in to confirm you're not a bot", "robot"),
        ("ERROR: Unable to download webpage: <urlopen error [Errno -2] Name or service not known>", "conexión"),
        ("ERROR: [youtube] x: Unable to download API page: ('Unable to connect to proxy')", "conexión"),
        ("ERROR: algo raro", "yt-dlp no ha podido"),
    ],
)
def test_download_errors_are_explained(stderr, expected):
    err = dl.explain_error(stderr)
    assert expected in err.message
    assert err.detail


FAKE_YTDLP = r'''
import json, os, sys
args = sys.argv[1:]
url = args[-1]
if "fail" in url:
    print("ERROR: [youtube] xyz: Video unavailable", file=sys.stderr); sys.exit(1)
if "--dump-single-json" in args:
    print(json.dumps({"id": "xyz", "title": "Título: con ñ / raro", "duration": 6, "uploader": "Canal",
                      "webpage_url": url, "extractor_key": "Youtube"}))
    sys.exit(0)
tmpl = args[args.index("-o") + 1]
dest = tmpl.replace("%(title).80B", "Título_ con ñ _ raro").replace("%(id)s", "xyz").replace("%(ext)s", "mp4")
for done in (0, 50, 100):
    print("MISPROG|%d|100|NA|10|1|137" % done, flush=True)
src = os.environ["FAKE_YTDLP_SOURCE"]
with open(src, "rb") as a, open(dest, "wb") as b:
    b.write(a.read())
print("MISFILE|" + dest)
'''


@pytest.fixture
def fake_ytdlp(tmp_path, settings, monkeypatch, sample_video):
    script = tmp_path / "fake_ytdlp.py"
    script.write_text(FAKE_YTDLP, encoding="utf-8")
    monkeypatch.setattr(dl.tools, "ytdlp_command", lambda s: [sys.executable, str(script)])
    monkeypatch.setenv("FAKE_YTDLP_SOURCE", str(sample_video))
    return script


@needs_ffmpeg
def test_downloader_with_fake_ytdlp(fake_ytdlp, settings, tmp_path):
    d = dl.Downloader(settings)
    events = []
    res = d.download("https://www.youtube.com/watch?v=xyz", tmp_path / "dl", "720", progress=lambda f, t: events.append(f))
    assert res.path.is_file() and res.metadata["title"].startswith("Título")
    assert events[-1] == 1.0
    with pytest.raises(DownloadError) as exc:
        d.download("https://www.youtube.com/watch?v=fail", tmp_path / "dl")
    assert "no está disponible" in exc.value.message


def test_download_args_never_use_shell_and_separate_url(fake_ytdlp, settings, monkeypatch):
    captured = {}

    def fake_run(args, **kw):
        captured["args"] = args
        raise CancelledError()

    monkeypatch.setattr(dl, "run_process", fake_run)
    d = dl.Downloader(settings)
    with pytest.raises(CancelledError):
        d.fetch_metadata("https://x.com/a/status/1?x=1&y=$(rm -rf)")
    assert captured["args"][-2] == "--"
    assert captured["args"][-1].endswith("$(rm -rf)")


# ---------------------------------------------------------------------------
# Whisper (worker real con un paquete «whisper» simulado)
# ---------------------------------------------------------------------------


def _wav(tmp_path: Path, seconds=6.0) -> Path:
    import wave

    p = tmp_path / "audio con espacio.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return p


def test_transcriber_streams_segments_and_detects_language(fake_whisper, settings, tmp_path):
    wav = _wav(tmp_path)
    tr = Transcriber(settings)
    segs, prog = [], []
    req = TranscriptionRequest(wav, tmp_path / "out.json", "medium", None, 6.0, tmp_path / "p.jsonl")
    doc = tr.transcribe(req, on_segment=segs.append, progress=lambda f, t: prog.append(f))
    assert [s.text for s in segs] == ["Hola a todos, bienvenidos.", "Hoy hablamos de 3 temas.", "Gracias por vuestra atención."]
    assert doc.language == "es"
    assert len(doc.segments) == 3
    assert any(p is not None and p > 0.9 for p in prog)
    assert doc.meta["engine"] == "openai-whisper"


def test_transcriber_resumes_from_partial(fake_whisper, settings, tmp_path):
    wav = _wav(tmp_path)
    partial = tmp_path / "p.jsonl"
    signature = {"backend": "openai-whisper", "model": "medium", "language": "es", "audio_size": wav.stat().st_size,
                 "timing": "words"}
    partial.write_text(
        json.dumps({"signature": signature}) + "\n" + json.dumps({"start": 0.0, "end": 2.0, "text": "YA HECHO"}) + "\n",
        encoding="utf-8",
    )
    doc = Transcriber(settings).transcribe(TranscriptionRequest(wav, tmp_path / "o.json", "medium", "es", 6.0, partial))
    assert [s.text for s in doc.segments] == ["YA HECHO", "Hoy hablamos de 3 temas.", "Gracias por vuestra atención."]


def test_transcriber_model_missing(fake_whisper, settings, tmp_path):
    (fake_whisper / "tiny.pt").unlink()
    with pytest.raises(TranscriptionError) as exc:
        Transcriber(settings).transcribe(TranscriptionRequest(_wav(tmp_path), tmp_path / "o.json", "tiny", "es", 6.0))
    assert "modelo" in exc.value.message.lower()


def test_transcriber_oom_is_explained(fake_whisper, settings, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_WHISPER_FAIL", "oom")
    with pytest.raises(TranscriptionError) as exc:
        Transcriber(settings).transcribe(TranscriptionRequest(_wav(tmp_path), tmp_path / "o.json", "medium", "es", 6.0))
    assert "memoria" in exc.value.message.lower()


def test_transcriber_backend_missing(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "vacío"))
    settings.whisper_python = sys.executable
    settings.whisper_backend = "openai-whisper"
    with pytest.raises(TranscriptionError) as exc:
        Transcriber(settings).transcribe(TranscriptionRequest(_wav(tmp_path), tmp_path / "o.json", "medium", "es", 6.0))
    assert "no está instalado" in exc.value.message


def test_transcriber_cancel(fake_whisper, settings, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_WHISPER_SLOW", "3")
    token = CancelToken()
    threading.Timer(1.0, token.cancel).start()
    with pytest.raises(CancelledError):
        Transcriber(settings).transcribe(
            TranscriptionRequest(_wav(tmp_path), tmp_path / "o.json", "medium", "es", 6.0), cancel=token
        )


# ---------------------------------------------------------------------------
# Traducción (Ollama simulado en localhost)
# ---------------------------------------------------------------------------


def _doc():
    return SubtitleDocument(
        [Segment(i, i + 1, f"Line {i} with 1{i}0 units") for i in range(7)], "en"
    )


def test_translation_preserves_count_and_timing(fake_ollama, settings):
    t = Translator(settings)
    t.check_ready("gemma3:4b")
    cfg = TranslationConfig("gemma3:4b", "en", "es", batch_size=3, glossary=[("units", "unidades")])
    out = t.translate(_doc(), cfg)
    assert len(out.segments) == 7
    assert [(s.start, s.end) for s in out.segments] == [(s.start, s.end) for s in _doc().segments]
    assert out.segments[0].text == "[ES] Line 0 with 100 units"
    system = fake_ollama.requests[0]["messages"][0]["content"]
    assert "units => unidades" in system and "Spain" in system
    # El contexto previo viaja en los lotes siguientes.
    assert "previous_context" in fake_ollama.requests[1]["messages"][1]["content"]


def test_translation_recovers_from_wrong_item_count(fake_ollama, settings):
    fake_ollama.drop_first_item_times = 3  # el lote falla dos veces y luego se traduce línea a línea
    out = Translator(settings).translate(_doc(), TranslationConfig("gemma3:4b", "en", "ca", batch_size=4))
    assert len(out.segments) == 7
    assert all(s.text.startswith("[CA]") for s in out.segments)
    assert "traducido aislado" in out.segments[0].flags


def test_translation_model_not_installed(fake_ollama, settings):
    with pytest.raises(DependencyError):
        Translator(settings).check_ready("modelo-inexistente")


def test_ollama_unreachable(settings):
    settings.ollama_url = "http://127.0.0.1:9"
    with pytest.raises(DependencyError) as exc:
        Translator(settings).client.models()
    assert "Ollama" in exc.value.message


def test_remote_ai_endpoint_rejected(settings):
    settings.ollama_url = "https://api.example.com"
    with pytest.raises(NetworkPolicyError):
        Translator(settings)


def test_quality_flags_and_glossary():
    assert FLAG_NUMBERS in quality_flags("Costó 1.500 euros", "It cost 1,600 euros")
    assert quality_flags("Costó 1.500 euros", "It cost 1,500 euros") == []
    assert parse_glossary("# comentario\nBDO = BDO\nauditoría -> audit\nmal") == [("BDO", "BDO"), ("auditoría", "audit")]
