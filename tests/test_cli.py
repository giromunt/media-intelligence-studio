from mis import cli
from mis.core.config import save_settings


def test_cli_process_subtitles(settings, fake_ollama, tmp_path, capsys):
    save_settings(settings)
    srt = tmp_path / "charla.en.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nGood morning\n", encoding="utf-8")
    assert cli.main(["process", str(srt), "--to", "es"]) == 0
    out = capsys.readouterr().out
    assert "charla.es.srt" in out and "charla.en.vtt" in out


def test_cli_rejects_unknown_format(settings, tmp_path):
    save_settings(settings)
    f = tmp_path / "doc.pdf"
    f.write_text("x")
    assert cli.main(["process", str(f)]) == 2
