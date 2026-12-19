"""v0.11.2: descargas cortadas, transcripciones incompletas y «Volver a transcribir»."""

from __future__ import annotations

import pytest

from mis.core import download as dl
from mis.core.errors import MISError
from mis.podcasts import feeds, indexer
from mis.podcasts.library import INDEXED, NEW, Library

DATA = bytes(range(256)) * 400  # 102 400 bytes


class FakeResp:
    def __init__(self, body: bytes, total: int, status: int = 200):
        self.body, self.status = body, status
        self.headers = {"Content-Length": str(total)}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        chunk, self.body = self.body[:n], self.body[n:]
        return chunk


def test_download_resumes_after_server_cut(tmp_path, monkeypatch):
    calls = []

    def urlopen(req, timeout=0):
        rng = req.headers.get("Range")
        calls.append(rng)
        if rng is None:  # el servidor corta a los 30 000 bytes sin error
            return FakeResp(DATA[:30000], len(DATA))
        start = int(rng.split("=")[1].rstrip("-"))
        return FakeResp(DATA[start:], len(DATA) - start, status=206)

    monkeypatch.setattr(dl.net, "urlopen", urlopen)
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    out = dl.download("https://x/ep.mp3", tmp_path / "ep.mp3")
    assert out.read_bytes() == DATA and calls == [None, "bytes=30000-"]


def test_download_never_accepts_a_short_file(tmp_path, monkeypatch):
    monkeypatch.setattr(dl.net, "urlopen", lambda req, timeout=0: FakeResp(DATA[:1000], len(DATA)))
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    with pytest.raises(MISError):
        dl.download("https://x/ep.mp3", tmp_path / "ep.mp3")
    assert not (tmp_path / "ep.mp3").exists() and not (tmp_path / "ep.mp3.part").exists()


def test_download_restarts_if_server_ignores_range(tmp_path, monkeypatch):
    n = {"i": 0}

    def urlopen(req, timeout=0):
        n["i"] += 1
        return FakeResp(DATA[:500] if n["i"] == 1 else DATA, len(DATA))  # 200 completo, sin 206

    monkeypatch.setattr(dl.net, "urlopen", urlopen)
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    assert dl.download("https://x/a.mp3", tmp_path / "a.mp3").read_bytes() == DATA


def _lib(tmp_path, settings):
    from test_v09 import FEED

    settings.workspace_dir = str(tmp_path / "ws")
    settings.podcast_export_dir = str(tmp_path / "Podcasts")
    settings.podcast_summaries = settings.podcast_laughs = False
    lib = Library(indexer.library_path(settings))
    pid, _ = lib.upsert_channel(feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml"))
    return lib, lib.episodes(pid)[0]  # 121: 2 h 15 min según el RSS


def test_short_audio_is_downloaded_again(tmp_path, settings, monkeypatch):
    from test_v010 import _factory

    from mis.engines import ffmpeg as ff

    lib, ep = _lib(tmp_path, settings)
    calls: list[str] = []
    f = _factory(monkeypatch, calls)
    durations = iter([754.0, ep.duration])  # primero 12:34 (cortado), luego completo
    monkeypatch.setattr(ff, "probe", lambda t, p: {"duration": next(durations)})
    indexer.index_episode(lib, settings, ep, "es", factory=f)
    assert calls.count("download") == 2 and lib.episode(ep.id).status == INDEXED
    # si sigue cortado: error claro, nada indexado
    lib2, ep2 = _lib(tmp_path / "b", settings)
    monkeypatch.setattr(ff, "probe", lambda t, p: {"duration": 754.0})
    with pytest.raises(MISError, match="incompleto"):
        indexer.index_episode(lib2, settings, ep2, "es", factory=f)
    assert lib2.episode(ep2.id).status != INDEXED
    lib.close()
    lib2.close()


def test_incomplete_transcript_detected_and_redone(qtbot, tmp_path, settings, monkeypatch):
    from mis.ui.podcasts_page import PodcastsPage

    lib, ep = _lib(tmp_path, settings)
    lib.store_transcript(ep.id, [{"start": 0, "end": 754, "text": "solo el principio"}], "small", "es")
    lib.set_laughs(ep.id, {"model": "yamnet-2", "moments": []})
    row = lib.episode(ep.id)
    assert row.status == INDEXED and row.incomplete and round(row.transcript_end) == 754
    lib.close()
    settings.podcast_check_on_start = False
    page = PodcastsPage(lambda: settings)
    qtbot.addWidget(page)
    page._reload_channels()
    it = page._items[ep.id]
    assert it.text(3) == "Incompleta (12 de 135 min)" and it.data(0, 10) is not None  # se puede marcar
    queued = []
    monkeypatch.setattr(page.queue, "enqueue", lambda ids: queued.extend(ids) or len(ids))
    tpath = indexer.transcript_path(settings, page.lib.episode(ep.id))
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text("{}")
    page.retranscribe(page.lib.episode(ep.id), ask=False)
    row = page.lib.episode(ep.id)
    assert queued == [ep.id] and row.status == NEW and row.transcript_end == 0 and not row.has_laughs
    assert not tpath.exists() and page.lib.search("principio") == []
    page.shutdown()


def test_ivoox_listen_url_first():
    from mis.podcasts.library import EpisodeRow

    ep = EpisodeRow(1, 1, "https://www.ivoox.com/119391066", "191", None, 0, 12121, 
                    "https://www.ivoox.com/tdc-191_mf_119391066_feed_1.mp3?d=1", "", NEW, "", "", "", "")
    assert indexer.audio_urls(ep) == ["https://www.ivoox.com/listen_mn_119391066_1.mp3",
                                      "https://www.ivoox.com/tdc-191_mf_119391066_feed_1.mp3?d=1"]
    other = EpisodeRow(2, 1, "g", "x", None, 0, 60, "https://cdn.example.com/a.mp3", "", NEW, "", "", "", "")
    assert indexer.audio_urls(other) == ["https://cdn.example.com/a.mp3"]
