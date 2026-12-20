"""v0.11.4: archivo completo aunque el RSS no llegue a 250 (iVoox) y RSS por páginas (RTVE)."""
from __future__ import annotations

import re

from mis.podcasts import feeds
from mis.podcasts.library import Library

RTVE = "http://www.rtve.es/api/programas/1938/audios.rss"


def _item(n):
    return (f"<item><title>Doc {n}</title><guid>https://www.rtve.es/a/{n}/</guid>"
            f"<enclosure url='https://ztnr.rtve.es/ztnr/{n}.mp3' length='5000000'/></item>")


def _rtve_fake(total=130):
    ids = list(range(total, 0, -1))
    calls = []

    def page(items):
        return (f"<rss><channel><title>Documentos RNE</title><link>https://www.rtve.es/play/audios/documentos-rne/</link>"
                f"{''.join(_item(n) for n in items)}</channel></rss>").encode()

    def fetch(url):
        calls.append(url)
        if url == RTVE:
            return url, page(ids[:20])
        m = re.search(r"page=(\d+)&size=(\d+)", url)
        if m:
            p, size = int(m.group(1)), int(m.group(2))
            return url, page(ids[(p - 1) * size:p * size])
        raise feeds.MISError("404", detail=url)

    return fetch, calls


def test_rtve_feed_reads_all_pages(tmp_path):
    fetch, calls = _rtve_fake()
    ch, archived = feeds.load_channel_full(RTVE, fetch, delay=0)
    assert archived and len(ch.episodes) == 130
    assert len({e.guid for e in ch.episodes}) == 130 and ch.episodes[-1].title == "Doc 1"
    assert sum("page=" in c for c in calls) == 3  # 60 + 60 + 10
    lib = Library(tmp_path / "b.sqlite")
    pid, new = lib.upsert_channel(ch)
    assert new == 130
    # al revisar después (archivo hecho) solo se lee el RSS normal
    fetch, calls = _rtve_fake()
    ch, archived = feeds.load_channel_full(RTVE, fetch, delay=0, archive=False)
    assert not archived and len(ch.episodes) == 20 and calls == [RTVE]
    assert lib.upsert_channel(ch)[1] == 0
    lib.close()


def test_rtve_archive_failure_keeps_feed():
    def fetch(url):
        if url == RTVE:
            return _rtve_fake()[0](url)
        raise feeds.MISError("x")

    ch, archived = feeds.load_channel_full(RTVE, fetch, delay=0)
    assert len(ch.episodes) == 20 and not archived


def test_ivoox_small_feed_cap_is_completed(tmp_path):
    from test_v09 import _ivoox_fake

    fetch, calls = _ivoox_fake(total_feed=100, old=20)  # como Coffee Break: RSS de 100
    ch, archived = feeds.load_channel_full("https://feeds.ivoox.com/feed_fg_f1153358_filtro_1.xml", fetch, delay=0)
    assert archived and len(ch.episodes) == 120
    # una revisión posterior con todo ya guardado no lee ninguna página de episodio
    lib = Library(tmp_path / "b.sqlite")
    lib.upsert_channel(ch)
    fetch, calls = _ivoox_fake(total_feed=100, old=20)
    ch2, _ = feeds.load_channel_full(ch.feed_url, fetch, delay=0, known=lib.guids(ch.feed_url), archive=False)
    assert len(ch2.episodes) == 100 and not any("_rf_" in c for c in calls)
    lib.close()
