"""v0.12.0: solo descargar el mp3 (sin transcribir), carpeta de mp3 propia y cierre de procesos en Windows."""
from __future__ import annotations

from pathlib import Path

import pytest

from mis.core.errors import MISError
from mis.podcasts import indexer
from mis.podcasts.library import INDEXED, NEW


def _fake_dl(monkeypatch, calls, bodies=None):
    def fake_download(url, dest, **kw):
        calls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((bodies or {}).get(url, b"mp3 entero"))
        return dest

    monkeypatch.setattr(indexer.dl, "download", fake_download)


def test_download_only_goes_to_audio_folder_without_indexing(tmp_path, settings, monkeypatch):
    from test_v012 import _lib

    lib, ep = _lib(tmp_path, settings)
    settings.podcast_audio_dir = str(tmp_path / "NAS" / "Podcasts")
    calls: list[str] = []
    _fake_dl(monkeypatch, calls)
    path = indexer.download_audio(lib, settings, ep, probe=lambda p: ep.duration)
    assert path.parent == tmp_path / "NAS" / "Podcasts" / "Los Aristócratas"
    assert path.suffix == ".mp3" and path.read_bytes() == b"mp3 entero" and len(calls) == 1
    row = lib.episode(ep.id)
    assert row.status == NEW and row.keep_audio and row.local_audio == str(path) and row.size == path.stat().st_size
    assert indexer.has_local_audio(row)
    # otra vez: ya está, no se vuelve a bajar
    indexer.download_audio(lib, settings, row, probe=lambda p: ep.duration)
    assert len(calls) == 1
    # sin carpeta propia: «Audio» junto a las transcripciones
    settings.podcast_audio_dir = ""
    assert indexer.audio_root(settings, "Los Aristócratas") == tmp_path / "Podcasts" / "Los Aristócratas" / "Audio"
    lib.close()


def test_download_only_rejects_cut_file_and_tries_next_url(tmp_path, settings, monkeypatch):
    from test_v012 import _lib

    lib, ep = _lib(tmp_path, settings)
    lib.db.execute("UPDATE episodes SET audio_url='https://www.ivoox.com/x_mf_119391066_feed_1.mp3' WHERE id=?", (ep.id,))
    ep = lib.episode(ep.id)
    calls: list[str] = []
    _fake_dl(monkeypatch, calls, {indexer.audio_urls(ep)[0]: b"cortado"})
    durations = {b"cortado": 754.0, b"mp3 entero": ep.duration}
    path = indexer.download_audio(lib, settings, ep, probe=lambda p: durations[Path(p).read_bytes()])
    assert len(calls) == 2 and path.read_bytes() == b"mp3 entero"
    # si todos salen cortados: error y ningún mp3 a medias
    lib2, ep2 = _lib(tmp_path / "b", settings)
    _fake_dl(monkeypatch, [], {})
    with pytest.raises(MISError, match="incompleto"):
        indexer.download_audio(lib2, settings, ep2, probe=lambda p: 754.0)
    assert not indexer.kept_audio_path(settings, ep2.podcast_title, ep2).exists()
    assert not lib2.episode(ep2.id).keep_audio
    lib.close()
    lib2.close()


def test_indexing_later_reuses_downloaded_mp3(tmp_path, settings, monkeypatch):
    from test_v010 import _factory
    from test_v012 import _lib

    lib, ep = _lib(tmp_path, settings)
    calls: list[str] = []
    f = _factory(monkeypatch, calls)
    indexer.download_audio(lib, settings, ep, probe=lambda p: 1e6)
    assert calls == ["download"]
    indexer.index_episode(lib, settings, lib.episode(ep.id), "es", factory=f)
    row = lib.episode(ep.id)
    assert calls == ["download", "whisper"] and row.status == INDEXED
    assert indexer.has_local_audio(row)  # se conserva después de indexar
    lib.close()


def test_download_button_downloads_checked(qtbot, tmp_path, settings, monkeypatch):
    from test_v012 import _lib
    from mis.ui.podcasts_page import PodcastsPage

    lib, _ = _lib(tmp_path, settings)
    lib.close()
    settings.podcast_check_on_start = False
    settings.podcast_audio_dir = str(tmp_path / "NAS")
    page = PodcastsPage(lambda: settings)
    qtbot.addWidget(page)
    page._reload_channels()
    assert not page.dl_btn.isEnabled()
    for it in page._items.values():
        it.setCheckState(0, __import__("PySide6.QtCore").QtCore.Qt.CheckState.Checked)
    assert page.dl_btn.isEnabled()
    _fake_dl(monkeypatch, [])
    monkeypatch.setattr(indexer, "_audio_seconds", lambda s, p: 1e6)
    page.download_episodes(page._checked(), ask=False)
    assert page.busy() and page.stop_btn.isEnabled()
    qtbot.waitUntil(lambda: page._dl_cancel is None, timeout=10000)
    rows = [page.lib.episode(i) for i in page._items]
    assert all(indexer.has_local_audio(r) and r.status == NEW for r in rows)
    assert "2 mp3" in page.status.text() and "mp3" in next(iter(page._items.values())).text(3)
    page.download_episodes(page._checked(), ask=False)  # nada pendiente
    assert "ya tienen" in page.status.text()
    page.shutdown()


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="taskkill solo en Windows")
def test_kill_tree_falls_back_when_taskkill_does_nothing(monkeypatch):
    import subprocess
    import sys

    from mis.core import process

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(process.subprocess, "run", lambda *a, **k: None)  # taskkill «falla» sin avisar
    process.kill_tree(proc)
    assert proc.poll() is not None


def test_read_rest_does_not_hang_on_inherited_pipe():
    """Lanzador que deja un hijo vivo con la tubería abierta (shim de Chocolatey)."""
    import subprocess
    import sys
    import time

    from mis.core.process import read_rest

    code = ("import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)']); "
            "sys.stdout.write('hola'); sys.stdout.flush()")
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    proc.wait(timeout=20)
    t0 = time.monotonic()
    assert read_rest(proc.stdout, timeout=1.0) == b""  # el nieto sigue con la tubería abierta
    assert time.monotonic() - t0 < 5
    proc2 = subprocess.Popen([sys.executable, "-c", "print('fin')"], stdout=subprocess.PIPE)
    proc2.wait(timeout=20)
    assert read_rest(proc2.stdout).strip() == b"fin"
