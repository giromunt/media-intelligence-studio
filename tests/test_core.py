import sys
import threading
import time

import pytest

from mis.core import netpolicy, paths
from mis.core.cancel import CancelToken
from mis.core.config import Settings, load_settings, save_settings
from mis.core.errors import CancelledError, DependencyError, NetworkPolicyError
from mis.core.process import run_process


def test_safe_filename_windows_rules():
    assert paths.safe_filename('a<b>c:"d/e\\f|g?h*') == "a_b_c__d_e_f_g_h_"
    assert paths.safe_filename("Vídeo con acentos ñ  ") == "Vídeo con acentos ñ"
    assert paths.safe_filename("CON") == "CON_media"
    assert paths.safe_filename("") == "media"
    assert len(paths.safe_filename("x" * 300, max_len=50)) == 50


def test_settings_roundtrip_ignores_unknown(tmp_path):
    p = tmp_path / "s.json"
    s = Settings(ollama_model="otro", max_line_chars=37)
    save_settings(s, p)
    loaded = load_settings(p)
    assert loaded.ollama_model == "otro" and loaded.max_line_chars == 37
    p.write_text('{"ollama_model": "x", "campo_desconocido": 1}', encoding="utf-8")
    assert load_settings(p).ollama_model == "x"


def test_corrupt_settings_are_preserved(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{no es json", encoding="utf-8")
    s = load_settings(p)
    assert isinstance(s, Settings)
    assert (tmp_path / "s.corrupt.json").exists()


@pytest.mark.parametrize(
    "url,ok",
    [
        ("http://127.0.0.1:11434", True),
        ("http://localhost:11434/api/chat", True),
        ("http://[::1]:11434", True),
        ("https://api.openai.com/v1", False),
        ("http://192.168.1.10:11434", False),
        ("http://localhost.evil.com", False),
        ("file:///etc/passwd", False),
    ],
)
def test_network_policy_only_loopback(url, ok):
    assert netpolicy.is_local_url(url) is ok
    if not ok:
        with pytest.raises(NetworkPolicyError):
            netpolicy.ensure_local_ai_endpoint(url)


def test_run_process_streams_lines_and_handles_unicode():
    lines = []
    res = run_process([sys.executable, "-c", "print('línea ñ 1'); print('dos')"], on_stdout=lines.append)
    assert res.ok
    assert lines == ["línea ñ 1", "dos"]


def test_run_process_arguments_are_not_shell_interpreted(tmp_path):
    marker = tmp_path / "pwned"
    evil = f"x; touch {marker} & echo"
    res = run_process([sys.executable, "-c", "import sys; print(sys.argv[1])", evil])
    assert res.stdout_tail == [evil]
    assert not marker.exists()


def test_run_process_missing_program():
    with pytest.raises(DependencyError):
        run_process(["programa-que-no-existe-xyz"])


def test_run_process_cancellation_kills_child():
    token = CancelToken()
    threading.Timer(0.5, token.cancel).start()
    t0 = time.time()
    with pytest.raises(CancelledError):
        run_process([sys.executable, "-c", "import time; time.sleep(30)"], cancel=token)
    assert time.time() - t0 < 10


def test_whisper_model_dir_found_in_tools_root(tmp_path, monkeypatch):
    from mis.engines import tools

    root = tmp_path / "Whisper"
    (root / "modelos").mkdir(parents=True)
    (root / "modelos" / "medium.pt").write_bytes(b"x")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache-vacia"))
    monkeypatch.setattr(tools.Path, "home", lambda: tmp_path / "home")
    tools.clear_cache()
    s = Settings(tools_search_root=str(root))
    assert tools.whisper_model_dir(s) == str(root / "modelos")
    s.whisper_model_dir = "X:/elegida"
    assert tools.whisper_model_dir(s) == "X:/elegida"
