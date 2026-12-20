"""v0.9: módulo de podcasts (iVoox/RSS → episodios → Whisper → buscador)."""

from __future__ import annotations

import json

import pytest

from mis.core.errors import MISError
from mis.podcasts import feeds, indexer
from mis.podcasts.library import ERROR, INDEXED, NEW, QUEUED, Library, chunk_segments, fts_query

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
<channel>
  <title>Los Aristócratas</title><link>https://www.ivoox.com/podcast-aristocratas_sq_f1320674_1.html</link>
  <language>es-es</language><itunes:author>Víctor Olid</itunes:author>
  <itunes:image href="https://img.example/a.jpg"/>
  <item><title>121. 10 años de aristocracia</title><guid>ep121</guid>
    <pubDate>Tue, 02 Dec 2025 10:00:00 +0100</pubDate><itunes:duration>02:15:33</itunes:duration>
    <enclosure url="https://www.ivoox.com/ep121_mf_1_1.mp3?t=abc" type="audio/mpeg" length="1"/>
    <description><![CDATA[<p>Diez &amp; años</p>]]></description><itunes:episode>121</itunes:episode></item>
  <item><title>120. Otro</title><guid>ep120</guid><pubDate>Tue, 18 Nov 2025 10:00:00 +0100</pubDate>
    <itunes:duration>12345</itunes:duration><enclosure url="https://www.ivoox.com/ep120.mp3" type="audio/mpeg"/></item>
  <item><title>Sin audio</title><guid>x</guid></item>
  <item><title>Duplicado</title><guid>ep120</guid><enclosure url="https://www.ivoox.com/ep120b.mp3"/></item>
</channel></rss>""".encode("utf-8")


def test_ivoox_links_resolve_to_feed():
    assert feeds.ivoox_feed_url("https://www.ivoox.com/podcast-aristocratas_sq_f1320674_1.html") == \
        "https://feeds.ivoox.com/feed_fg_f1320674_filtro_1.xml"
    calls = []

    def fetch(url):
        calls.append(url)
        if "go.ivoox.com" in url:  # enlace corto: redirige a la página del canal
            return "https://www.ivoox.com/podcast-aristocratas_sq_f1320674_1.html", b"<html>pagina</html>"
        assert url == "https://feeds.ivoox.com/feed_fg_f1320674_filtro_1.xml"
        return url, FEED

    url, data = feeds.resolve_feed("https://go.ivoox.com/sq/320674", fetch)
    assert url.endswith("_filtro_1.xml") and data == FEED and len(calls) == 2
    # página sin el id en la dirección: se busca el enlace RSS dentro del HTML
    page = b'<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>'
    hits = {"https://example.com/show": ("https://example.com/show", page),
            "https://example.com/feed.xml": ("https://example.com/feed.xml", FEED)}
    assert feeds.resolve_feed("https://example.com/show", lambda u: hits[u])[0] == "https://example.com/feed.xml"
    with pytest.raises(MISError):
        feeds.resolve_feed("https://example.com/x", lambda u: (u, b"<html>nada</html>"))
    with pytest.raises(MISError):
        feeds.resolve_feed("no es un enlace", lambda u: (u, b""))


def test_parse_feed():
    ch = feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml")
    assert ch.title == "Los Aristócratas" and ch.language == "es" and ch.author == "Víctor Olid"
    assert [e.guid for e in ch.episodes] == ["ep121", "ep120"]  # sin audio y duplicados fuera
    e = ch.episodes[0]
    assert e.duration == 2 * 3600 + 15 * 60 + 33 and e.number == 121 and e.description == "Diez & años"
    assert e.published > 0 and ch.episodes[1].duration == 12345
    with pytest.raises(MISError):
        feeds.parse_feed(b"<rss><channel>", "u")


def test_chunks_and_query():
    segs = [{"start": i * 4.0, "end": i * 4.0 + 3.5, "text": f"frase {i}"} for i in range(20)]
    chunks = chunk_segments(segs, 30)
    assert chunks[0][0] == 0 and chunks[0][1] <= 30 and len(chunks) == 3
    assert " ".join(c[2] for c in chunks) == " ".join(s["text"] for s in segs)
    assert fts_query('hola "Real Madrid" fútbol* -tenis') == '"hola" AND "Real Madrid" AND "fútbol"* NOT "tenis"'
    assert fts_query("NEAR( OR AND ) ^ :") == '"NEAR" AND "OR" AND "AND"'
    assert fts_query("  ") == ""


def test_library_search(tmp_path):
    lib = Library(tmp_path / "b.sqlite")
    ch = feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml")
    pid, new = lib.upsert_channel(ch, "https://go.ivoox.com/sq/320674")
    assert new == 2 and lib.upsert_channel(ch)[1] == 0
    eps = lib.episodes(pid)
    assert [e.title for e in eps][0].startswith("121") and all(e.status == NEW for e in eps)
    segs = [{"start": 0, "end": 5, "text": "Hoy hablamos de la Educación"},
            {"start": 5, "end": 9, "text": "y del Real Madrid."},
            {"start": 600, "end": 605, "text": "Otra cosa: Eddie Murphy."}]
    assert lib.store_transcript(eps[0].id, segs, "small", "es") == 2
    hits = lib.search("educacion")  # sin acento y en minúsculas
    assert len(hits) == 1 and hits[0].start == 0 and "[Educación]" in hits[0].snippet
    assert hits[0].podcast_title == "Los Aristócratas"
    assert lib.search('"real madrid"')[0].episode_title.startswith("121")
    assert lib.search("murphy")[0].start == 600
    assert lib.search("madrid -educacion") == []
    assert lib.search("inexistente") == [] and lib.search('"') == []
    assert lib.episode(eps[0].id).status == INDEXED and lib.stats()["indexed"] == 1
    lib.set_status(eps[1].id, "transcribing")
    assert lib.reset_interrupted() == [eps[1].id] and lib.episode(eps[1].id).status == QUEUED
    lib.remove_podcast(pid)
    assert lib.podcasts() == [] and lib.search("murphy") == []
    lib.close()


def test_index_episode_reuses_transcript_and_deletes_audio(tmp_path, settings, monkeypatch):
    from mis.engines import ffmpeg as ff
    from mis.subtitles.model import Segment, SubtitleDocument

    settings.workspace_dir = str(tmp_path / "ws")
    settings.podcast_export_dir = str(tmp_path / "Podcasts")
    settings.podcast_summaries = False
    lib = Library(indexer.library_path(settings))
    pid, _ = lib.upsert_channel(feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml"))
    ep = lib.episodes(pid)[0]
    downloaded = []

    def fake_download(url, dest, **kw):
        downloaded.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"mp3")
        return dest

    monkeypatch.setattr(indexer.dl, "download", fake_download)
    monkeypatch.setattr(ff, "probe", lambda t, p: {"duration": 1e6})
    monkeypatch.setattr(ff, "extract_audio", lambda t, a, w, d, **kw: w.parent.mkdir(parents=True, exist_ok=True) or w.write_bytes(b"wav") or w)
    monkeypatch.setattr(indexer, "needs_model_download", lambda s: False)
    seen = {}

    class FakeTranscriber:
        def transcribe(self, req, cancel=None, progress=None):
            seen["language"], seen["model"] = req.language, req.model
            assert req.vocabulary == "Los Aristócratas, Víctor Olid"
            return SubtitleDocument([Segment(1, 3, "Hablamos de inteligencia artificial")], "es", {})

    class Factory:
        def ffmpeg(self):
            return object()

        def transcriber(self):
            return FakeTranscriber()

    assert indexer.index_episode(lib, settings, ep, "es", factory=Factory(),
                                 vocabulary="Los Aristócratas, Víctor Olid") == 1
    assert seen == {"language": "es", "model": "small"} and downloaded == [indexer.audio_urls(ep)[0]]
    row = lib.episode(ep.id)
    assert row.status == INDEXED and row.local_audio == ""  # el mp3 se borra por defecto
    assert not indexer.episode_audio_path(settings, ep).exists()
    assert not indexer.transcript_path(settings, ep).with_name(f"{ep.id}.wav").exists()
    data = json.loads(indexer.transcript_path(settings, ep).read_text(encoding="utf-8"))
    assert data["segments"][0]["text"].startswith("Hablamos")
    txt = tmp_path / "Podcasts" / "Los Aristócratas" / "Transcripciones" / "121. 10 años de aristocracia.txt"
    assert indexer.txt_path(settings, "Los Aristócratas", ep) == txt
    raw = txt.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\r" not in raw and raw.count(b"\r\n") == raw.count(b"\n")
    body = txt.read_text(encoding="utf-8-sig")
    assert body.startswith("Los Aristócratas\n121. 10 años de aristocracia\n")
    assert "[00:00:01] Hablamos de inteligencia artificial" in body and "_" not in txt.name
    txt.unlink()
    assert indexer.export_existing(lib, settings) == 1 and txt.is_file()
    assert indexer.export_existing(lib, settings) == 0  # ya existe
    # reindexar reutiliza la transcripción: ni descarga ni Whisper
    lib.set_status(ep.id, NEW)
    assert indexer.index_episode(lib, settings, lib.episode(ep.id), "es", factory=None) == 1
    assert len(downloaded) == 1 and lib.search("inteligencia")[0].episode_id == ep.id
    lib.close()


def test_readable_names():
    assert indexer.short_title("Los Aristócratas - 113 - Charla", "Los Aristócratas") == "113 - Charla"
    assert indexer.short_title("Los Aristócratas -106 - Family Fax", "Los aristócratas") == "106 - Family Fax"
    assert indexer.short_title("Los Aristócratas", "Los Aristócratas") == "Los Aristócratas"
    assert indexer.readable_name("112 - Vincent Finch: 10 años / después?") == "112 - Vincent Finch - 10 años después"


def test_queue_marks_errors(qtbot, tmp_path, settings, monkeypatch):
    from mis.podcasts.queue import PodcastQueue

    settings.workspace_dir = str(tmp_path / "ws")
    lib = Library(indexer.library_path(settings))
    pid, _ = lib.upsert_channel(feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml"))
    ep = lib.episodes(pid)[0]

    def boom(*a, **kw):
        raise MISError("No se ha podido descargar el episodio.", hint="Comprueba la conexión.")

    monkeypatch.setattr(indexer, "index_episode", boom)
    q = PodcastQueue(lib, lambda: settings)
    with qtbot.waitSignal(q.idle, timeout=5000):
        q.enqueue([ep.id])
    row = lib.episode(ep.id)
    assert row.status == ERROR and "Comprueba la conexión" in row.error
    q.shutdown()
    lib.close()


def test_podcasts_module_in_window(qtbot, settings, tmp_path):
    from mis.jobs.store import JobStore
    from mis.ui.main_window import MainWindow

    settings.workspace_dir = str(tmp_path / "ws")
    settings.podcast_export_dir = str(tmp_path / "Podcasts")
    w = MainWindow(settings, store=JobStore(settings.resolved_workspace()), run_diagnostics=False)
    qtbot.addWidget(w)
    w.resize(1300, 800)
    w.show()
    assert w.podcasts is None and "podcasts" in w.home.cards  # sin biblioteca no se crea nada al abrir
    w.home.cards["podcasts"].click()
    page = w.podcasts
    assert w.module == "podcasts" and w.pages.currentWidget() is page
    assert not w.url_bar.isVisible() and not w.new_btn.isVisible() and w.tabs["podcasts"].isChecked()
    pid, _ = page.lib.upsert_channel(feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml"))
    page._reload_channels(select=pid)
    assert page.episodes.topLevelItemCount() == 2
    page._check_latest(1)
    assert len(page._checked()) == 1 and page.index_btn.isEnabled() and "2:15" not in page.estimate.text()
    eps = page.lib.episodes(pid)
    page.lib.store_transcript(eps[1].id, [{"start": 65, "end": 70, "text": "Hablamos de Eddie Murphy"}], "small", "es")
    page.query.setText("eddie")
    page.run_search()
    assert page.results.topLevelItemCount() == 1
    hit = page.results.topLevelItem(0).child(0)
    assert hit.text(0) == "1:05" and "«Eddie»" in hit.text(1)
    w.tabs["media"].click()
    assert w.module == "media" and w.pages.currentIndex() == 1
    w.set_module(None)
    assert "1 canal" in w.home.cards["podcasts"].info.text()


def _ivoox_fake(total_feed=250, old=3):
    """RSS lleno (250) + 2 páginas del canal + páginas de episodio, como iVoox."""
    items = "".join(
        f"<item><title>Ep {n}</title><guid>https://www.ivoox.com/{1000 + n}</guid>"
        f"<link>https://www.ivoox.com/ep-{n}-audios-mp3_rf_{1000 + n}_1.html</link>"
        f"<enclosure url='https://www.ivoox.com/ep-{n}_mf_{1000 + n}_feed_1.mp3'/></item>"
        for n in range(total_feed + old, old, -1))
    feed = (f"<rss><channel><title>TDC</title><link>https://www.ivoox.com/podcast-tdc_sq_f1153358_1.html</link>"
            f"{items}</channel></rss>").encode()
    every = list(range(total_feed + old, 0, -1))
    pages = {}
    per = (len(every) + 1) // 2
    for p in (1, 2):
        chunk = every[(p - 1) * per:p * per]
        pages[f"https://www.ivoox.com/podcast-tdc_sq_f1153358_{p}.html"] = "".join(
            f'<h3 data-v><a href="/ep-{n}-audios-mp3_rf_{1000 + n}_1.html" class="x">\n  Ep {n} &amp; listado\n</a></h3>'
            for n in chunk).encode()
    calls = []

    def fetch(url):
        calls.append(url)
        if url.endswith(".xml"):
            return url, feed
        if url in pages:
            return url, pages[url]
        m = __import__("re").search(r"_rf_(\d+)_1\.html", url)
        if m:
            n = int(m.group(1)) - 1000
            body = (f'<div data-prm-pubdate="2015-0{n}-01T08:00:00.000Z"></div><script type="application/ld+json">'
                    f'{{"@graph":[{{"@type":"PodcastEpisode","name":"Ep {n} completo","duration":"PT1H2M3S"}}]}}'
                    f'</script>')
            return url, body.encode()
        raise MISError("404", detail=url)

    return fetch, calls


def test_ivoox_archive_adds_episodes_beyond_feed_cap():
    fetch, calls = _ivoox_fake()
    ch, archived = feeds.load_channel_full("https://feeds.ivoox.com/feed_fg_f1153358_filtro_1.xml", fetch, delay=0)
    assert archived and len(ch.episodes) == 253
    old = ch.episodes[-3:]
    assert [e.title for e in old] == ["Ep 3 completo", "Ep 2 completo", "Ep 1 completo"]
    assert old[-1].guid == "https://www.ivoox.com/1001" and old[-1].duration == 3723
    assert old[-1].audio_url == "https://www.ivoox.com/episodio_mf_1001_feed_1.mp3" and old[-1].published > 0
    # solo se leen las páginas de los episodios que faltan
    assert sum("_rf_" in c for c in calls) == 3
    # si ya están en la biblioteca no se vuelven a leer
    fetch, calls = _ivoox_fake()
    ch, _ = feeds.load_channel_full("https://feeds.ivoox.com/feed_fg_f1153358_filtro_1.xml", fetch, delay=0,
                                    known=["https://www.ivoox.com/1001 x y", "a https://www.ivoox.com/ep-2_mf_1002_feed_1.mp3 b",
                                           "https://www.ivoox.com/1003"])
    assert len(ch.episodes) == 250 and not any("_rf_" in c for c in calls)
    # el tope del RSS cambia por canal (Coffee Break: 100): con 40 también se completa
    fetch, calls = _ivoox_fake(total_feed=40)
    ch, archived = feeds.load_channel_full("https://feeds.ivoox.com/feed_fg_f1153358_filtro_1.xml", fetch, delay=0)
    assert len(ch.episodes) == 43 and archived and sum("_rf_" in c for c in calls) == 3


def test_library_archive_flag(tmp_path):
    fetch, _ = _ivoox_fake()
    ch, archived = feeds.load_channel_full("https://feeds.ivoox.com/feed_fg_f1153358_filtro_1.xml", fetch, delay=0)
    lib = Library(tmp_path / "b.sqlite")
    pid, new = lib.upsert_channel(ch)
    assert new == 253 and not lib.podcast(pid).archive_done
    lib.mark_archive_done(pid)
    assert lib.podcast(pid).archive_done
    assert "Ep 1 completo" in [e.title for e in lib.episodes(pid)]
    assert len(lib.guids(ch.feed_url)) == 253
    lib.close()
