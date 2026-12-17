"""v0.11: pausa global, búsqueda de episodios nuevos al abrir y cifras de iVoox."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from mis.core import pause
from mis.core.cancel import CancelToken
from mis.podcasts import feeds
from mis.podcasts.library import Library

# Fragmento real de una página de canal de iVoox (diciembre de 2026), un episodio
LISTING = (
    '<div class="d-flex mb-3"><h3 data-v-12f93c7a><a href="/tdc-podcast-14-el-hombre-que-audios-mp3_rf_9170546_1.html" '
    'class="font-size-14" data-v-12f93c7a>\n   TDC Podcast - 14 - El hombre que quiso ser John Ford\n </a></h3>'
    '<span class="mr-2 text-gray"> 11 años </span> <div class="stats-flex-break"></div> '
    '<div class="d-flex align-items-center mr-n100 gap-2" data-v-12f93c7a><div class="stat" data-v-12f93c7a>'
    '<a href="#" class="material-icons-round like" data-v-12f93c7a></a> <span class="text-gray" data-v-12f93c7a>158</span>'
    '</div> <div class="stat" data-v-12f93c7a><span class="material-icons-round" data-v-12f93c7a></span> '
    '<span class="text-gray" data-v-12f93c7a>27</span></div> <div class="d-none d-sm-flex stat" data-v-12f93c7a>'
    '<span class="material-icons-round" data-v-12f93c7a></span> <span class="text-gray" data-v-12f93c7a>8.7k</span></div>'
    '</div><div class="text-gray font-size-11"> 01:22:17 </div></div>'
    '<h3><a href="/tdc-podcast-13-audios-mp3_rf_8720415_1.html" class="x">TDC 13</a></h3>'
    '<div class="stat"><a class="like"></a> <span class="text-gray">1,2M</span></div>'
)


def test_parse_counts_and_listing():
    assert feeds.parse_count("158") == 158 and feeds.parse_count("8.7k") == 8700
    assert feeds.parse_count("15,8k") == 15800 and feeds.parse_count("1,2M") == 1_200_000
    assert feeds.parse_count("1.234") == 1234 and feeds.parse_count("—") is None
    items = feeds.parse_listing(LISTING)
    assert items[0] == {"id": "9170546", "link": "https://www.ivoox.com/tdc-podcast-14-el-hombre-que-audios-mp3_rf_9170546_1.html",
                        "title": "TDC Podcast - 14 - El hombre que quiso ser John Ford", "likes": 158, "comments": 27,
                        "listens": 8700}
    assert items[1]["likes"] == 1_200_000 and items[1]["listens"] is None


def test_stats_saved_by_ivoox_id(tmp_path):
    feed = ("<rss><channel><title>TDC</title><link>https://www.ivoox.com/podcast-tdc_sq_f1153358_1.html</link>"
            "<item><title>14</title><guid>https://www.ivoox.com/9170546</guid>"
            "<enclosure url='https://www.ivoox.com/x_mf_9170546_feed_1.mp3'/></item>"
            "<item><title>13</title><guid>otro-guid</guid>"
            "<enclosure url='https://www.ivoox.com/y_mf_8720415_feed_1.mp3'/></item></channel></rss>").encode()
    pages = {"https://www.ivoox.com/podcast-tdc_sq_f1153358_1.html": LISTING.encode()}

    def fetch(url):
        if url.endswith(".xml"):
            return url, feed
        if url in pages:
            return url, pages[url]
        raise feeds.MISError("404")

    ch, archived = feeds.load_channel_full("https://feeds.ivoox.com/feed_fg_f1153358_filtro_1.xml", fetch, delay=0)
    assert not archived and ch.stats["9170546"] == (158, 27, 8700)
    lib = Library(tmp_path / "b.sqlite")
    pid, new = lib.upsert_channel(ch)
    eps = {e.title: e for e in lib.episodes(pid)}
    assert (eps["14"].listens, eps["14"].likes, eps["14"].comments) == (8700, 158, 27)
    assert eps["13"].likes == 1_200_000  # encontrado por el id del audio aunque el guid sea otro
    assert sorted(lib.last_new_ids) == sorted(e.id for e in eps.values())
    lib.upsert_channel(ch)
    assert lib.last_new_ids == []
    # si la web de iVoox falla, el RSS sigue valiendo
    ch2, _ = feeds.load_channel_full("https://feeds.ivoox.com/feed_fg_f1153358_filtro_1.xml",
                                     lambda u: (u, feed) if u.endswith(".xml") else (_ for _ in ()).throw(feeds.MISError("x")),
                                     delay=0)
    assert len(ch2.episodes) == 2 and ch2.stats == {}
    lib.close()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP en POSIX; en Windows se prueba en el PC")
def test_pause_freezes_and_resumes_child_process(tmp_path):
    from mis.core.process import run_process

    script = tmp_path / "count.py"
    script.write_text("import time,sys\nfor i in range(60):\n    print(i, flush=True)\n    time.sleep(0.05)\n")
    lines: list[str] = []
    result = {}
    t = threading.Thread(target=lambda: result.update(r=run_process([sys.executable, "-u", str(script)],
                                                                    on_stdout=lines.append)))
    t.start()
    try:
        while len(lines) < 5:
            time.sleep(0.02)
        pause.pause()
        assert pause.is_paused()
        time.sleep(0.3)
        frozen = len(lines)
        time.sleep(0.6)
        assert len(lines) - frozen <= 1  # congelado: no avanza
        pause.resume()
        t.join(10)
        assert result["r"].ok and len(lines) == 60  # sigue donde estaba, sin perder nada
    finally:
        pause.resume()


def test_wait_if_paused_and_cancel():
    pause.pause()
    try:
        tok = CancelToken()
        threading.Timer(0.3, tok.cancel).start()
        t0 = time.time()
        pause.wait_if_paused(tok, poll=0.05)  # sale al cancelar aunque siga la pausa
        assert 0.2 < time.time() - t0 < 2
    finally:
        pause.resume()
    t0 = time.time()
    pause.wait_if_paused()
    assert time.time() - t0 < 0.1


def test_podcast_queue_waits_while_paused(qtbot, tmp_path, settings, monkeypatch):
    from mis.podcasts import indexer
    from mis.podcasts.queue import PodcastQueue
    from test_v09 import FEED

    settings.workspace_dir = str(tmp_path / "ws")
    lib = Library(indexer.library_path(settings))
    pid, _ = lib.upsert_channel(feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml"))
    ran = []
    monkeypatch.setattr(indexer, "index_episode", lambda *a, **k: ran.append(1) or 0)
    pause.pause()
    q = PodcastQueue(lib, lambda: settings)
    try:
        q.enqueue([lib.episodes(pid)[0].id])
        time.sleep(0.8)
        assert ran == []  # en pausa no empieza
        with qtbot.waitSignal(q.idle, timeout=5000):
            pause.resume()
        assert ran == [1]
    finally:
        pause.resume()
        q.shutdown()
        lib.close()


def test_page_columns_startup_check_and_pause_button(qtbot, tmp_path, settings, monkeypatch):
    from mis.jobs.store import JobStore
    from mis.podcasts import indexer
    from mis.ui import podcasts_page as pp
    from mis.ui.main_window import MainWindow
    from test_v09 import FEED

    assert pp.count_text(8700) == "8,7k" and pp.count_text(15000) == "15k" and pp.count_text(None) == ""
    settings.workspace_dir = str(tmp_path / "ws")
    settings.podcast_export_dir = str(tmp_path / "Podcasts")
    settings.podcast_auto_index_new = True
    lib = Library(indexer.library_path(settings))
    ch = feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml")
    lib.upsert_channel(ch)
    lib.close()
    newer = feeds.parse_feed(FEED.replace(b"<item><title>121.", b"<item><title>122. Nuevo</title><guid>ep122</guid>"
                                          b"<pubDate>Tue, 09 Dec 2025 10:00:00 +0100</pubDate><enclosure url='https://x/122.mp3'/>"
                                          b"</item><item><title>121."), "https://feeds.ivoox.com/f.xml")
    newer.stats = {}
    monkeypatch.setattr(feeds, "load_channel_full", lambda *a, **k: (newer, False))
    monkeypatch.setattr(pp.QTimer, "singleShot", staticmethod(lambda ms, fn: fn()))  # sin esperar 6 s
    queued = []
    w = MainWindow(settings, store=JobStore(settings.resolved_workspace()), run_diagnostics=False)
    qtbot.addWidget(w)
    page = w.podcasts
    assert page is not None  # hay biblioteca: se abre sola para comprobar novedades
    monkeypatch.setattr(page.queue, "enqueue", lambda ids: queued.extend(ids))
    qtbot.waitUntil(lambda: bool(queued), timeout=5000)
    assert len(queued) == 1 and page.lib.episode(queued[0]).title.startswith("122")
    # columnas de iVoox y orden numérico
    eps = page.lib.episodes()
    page.lib.set_stats(eps[0].podcast_id, {})
    with page.lib._lock, page.lib.db:
        for e, (lst, lk) in zip(eps, [(900, 5), (8700, 158), (12000, 3)]):
            page.lib.db.execute("UPDATE episodes SET listens=?, likes=? WHERE id=?", (lst, lk, e.id))
    page._reload_channels()
    assert page.episodes.headerItem().text(4) == "Escuchas"
    page.episodes.sortByColumn(4, pp.Qt.SortOrder.DescendingOrder)
    top = [page.episodes.topLevelItem(i).text(4) for i in range(3)]
    assert top == ["12k", "8,7k", "900"]
    # botón de pausa: aparece con trabajo en marcha y cambia a «Reanudar»
    monkeypatch.setattr(page, "busy", lambda: True)
    w._update_pause_btn()
    assert not w.pause_btn.isHidden() and w.pause_btn.text() == "Pausar"
    w.toggle_pause()
    try:
        assert pause.is_paused() and w.pause_btn.text() == "Reanudar"
    finally:
        w.toggle_pause()
    assert not pause.is_paused()
    monkeypatch.setattr(page, "busy", lambda: False)  # al cerrar no debe preguntar
