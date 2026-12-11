"""Canales de podcast: enlace de iVoox (o RSS directo) → feed → episodios.

Solo se leen feeds RSS públicos. Los episodios de pago (premium/fans) de iVoox no
aparecen en el feed público y no se intenta acceder a ellos.

El XML descargado es contenido no confiable: se analiza con ``xml.etree`` (expat
no resuelve entidades externas) y el texto se trata solo como datos.
"""

from __future__ import annotations

import email.utils
import html
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable

from mis.core import net
from mis.core.errors import MISError
from mis.i18n import tr

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MediaIntelligenceStudio-Podcasts"
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
MAX_FEED_BYTES = 40 * 1024 * 1024

_IVOOX_ID = re.compile(r"_sq_f(\d+)_", re.I)
_IVOOX_FEED = re.compile(r"https?://(?:feeds|www)\.ivoox\.com/feed_fg_f\d+[^\"'<>\s]*?\.xml", re.I)
_RSS_LINK = re.compile(
    r"<link[^>]+type=[\"']application/rss\+xml[\"'][^>]*href=[\"']([^\"']+)[\"']"
    r"|<link[^>]+href=[\"']([^\"']+)[\"'][^>]*type=[\"']application/rss\+xml[\"']", re.I)

Fetch = Callable[[str], tuple[str, bytes]]  # url -> (url final tras redirecciones, contenido)


@dataclass
class Episode:
    guid: str
    title: str
    published: float  # epoch (0 si se desconoce)
    duration: float  # segundos (0 si se desconoce)
    audio_url: str
    link: str = ""
    description: str = ""
    number: int | None = None


@dataclass
class Channel:
    feed_url: str
    title: str
    author: str = ""
    language: str = ""
    image: str = ""
    link: str = ""
    episodes: list[Episode] = field(default_factory=list)


def http_fetch(url: str, timeout: float = 30) -> tuple[str, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with net.urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_FEED_BYTES + 1)
            final = resp.geturl()
    except OSError as exc:
        raise MISError(tr("No se ha podido abrir el enlace del podcast."),
                       hint=tr("Comprueba la conexión a Internet y que el enlace sea público."),
                       detail=f"{url}: {exc}") from exc
    if len(data) > MAX_FEED_BYTES:
        raise MISError(tr("El canal es demasiado grande para leerlo."), detail=url)
    return final, data


def ivoox_feed_url(url: str) -> str | None:
    """Feed RSS de un enlace de canal de iVoox (``…_sq_f1320674_1.html``)."""
    m = _IVOOX_ID.search(url)
    if m and "ivoox." in url.lower():
        return f"https://feeds.ivoox.com/feed_fg_f{m.group(1)}_filtro_1.xml"
    m = _IVOOX_FEED.search(url)
    return m.group(0) if m else None


def _looks_like_feed(data: bytes) -> bool:
    head = data[:2048].lstrip().lower()
    return head.startswith(b"<?xml") and (b"<rss" in data[:4096].lower()) or head.startswith(b"<rss")


def resolve_feed(url: str, fetch: Fetch = http_fetch) -> tuple[str, bytes]:
    """Devuelve ``(feed_url, xml)`` a partir de un enlace de iVoox, un enlace corto o un RSS."""
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        if url.lower().startswith(("go.ivoox.com", "www.ivoox.com", "ivoox.com", "feeds.ivoox.com")):
            url = "https://" + url
        else:
            raise MISError(tr("El enlace no es válido."), hint=tr("Pega el enlace del canal en iVoox o la dirección de su RSS."))
    direct = ivoox_feed_url(url)
    if direct:
        final, data = fetch(direct)
        return final, data
    final, data = fetch(url)  # enlace corto (go.ivoox.com) o página: seguir redirecciones
    if _looks_like_feed(data):
        return final, data
    candidate = ivoox_feed_url(final)
    if not candidate:
        text = data[:2_000_000].decode("utf-8", "replace")
        m = _IVOOX_FEED.search(text)
        if m:
            candidate = html.unescape(m.group(0))
        else:
            m = _RSS_LINK.search(text)
            if m:
                candidate = html.unescape(m.group(1) or m.group(2))
                if candidate.startswith("/"):
                    candidate = re.sub(r"^(https?://[^/]+).*$", r"\1", final) + candidate
    if not candidate:
        raise MISError(tr("No se ha encontrado el RSS de este podcast."),
                       hint=tr("Pega el enlace de la página del canal en iVoox (no el de un episodio) o la dirección de su RSS."),
                       detail=final)
    final, data = fetch(candidate)
    if not _looks_like_feed(data):
        raise MISError(tr("La dirección del RSS no devuelve un canal de podcast."), detail=final)
    return final, data


def parse_duration(text: str | None) -> float:
    text = (text or "").strip()
    if not text:
        return 0.0
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        return 0.0
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


def parse_date(text: str | None) -> float:
    if not text:
        return 0.0
    try:
        return email.utils.parsedate_to_datetime(text.strip()).timestamp()
    except (TypeError, ValueError, IndexError, OverflowError):
        return 0.0


_TAG = re.compile(r"<[^>]+>")


def plain_text(value: str | None, limit: int = 2000) -> str:
    text = html.unescape(_TAG.sub(" ", value or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _text(el: ET.Element | None, tag: str) -> str:
    if el is None:
        return ""
    child = el.find(tag)
    return (child.text or "").strip() if child is not None and child.text else ""


def parse_feed(data: bytes, feed_url: str) -> Channel:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise MISError(tr("El RSS del podcast no se puede leer."), detail=f"{feed_url}: {exc}") from exc
    ch = root.find("channel")
    if ch is None:
        raise MISError(tr("La dirección del RSS no devuelve un canal de podcast."), detail=feed_url)
    image = ""
    img = ch.find(f"{ITUNES}image")
    if img is not None:
        image = img.get("href", "")
    elif ch.find("image/url") is not None:
        image = _text(ch.find("image"), "url")
    channel = Channel(
        feed_url=feed_url,
        title=plain_text(_text(ch, "title"), 300) or tr("Podcast sin título"),
        author=plain_text(_text(ch, f"{ITUNES}author"), 300),
        language=_text(ch, "language").lower()[:2],
        image=image,
        link=_text(ch, "link"),
    )
    seen: set[str] = set()
    for item in ch.findall("item"):
        enc = item.find("enclosure")
        audio = enc.get("url", "").strip() if enc is not None else ""
        if not audio or not re.match(r"^https?://", audio, re.I):
            continue  # sin audio público
        guid = _text(item, "guid") or audio
        if guid in seen:
            continue
        seen.add(guid)
        number = _text(item, f"{ITUNES}episode")
        channel.episodes.append(Episode(
            guid=guid[:500],
            title=plain_text(_text(item, "title"), 500) or tr("Episodio sin título"),
            published=parse_date(_text(item, "pubDate")),
            duration=parse_duration(_text(item, f"{ITUNES}duration")),
            audio_url=audio,
            link=_text(item, "link"),
            description=plain_text(_text(item, "description") or _text(item, f"{ITUNES}summary")),
            number=int(number) if number.isdigit() else None,
        ))
    return channel


def load_channel(url: str, fetch: Fetch = http_fetch) -> Channel:
    feed_url, data = resolve_feed(url, fetch)
    return parse_feed(data, feed_url)


# --- Archivo de iVoox: episodios que ya no caben en el RSS ---------------------------
# El RSS público de iVoox solo lleva los 250 episodios más recientes. Los anteriores
# siguen publicados en las páginas del canal (20 por página) y su audio público está en
# la misma dirección que usa el RSS (``…_mf_<id>_feed_1.mp3``).
IVOOX_FEED_CAP = 250
_LIST_ITEM = re.compile(r'<h3[^>]*>\s*<a href="(/[^"]*?_rf_(\d+)_1\.html)"[^>]*>\s*([^<]+?)\s*</a>', re.S)
_PUBDATE = re.compile(r'data-prm-pubdate="([^"]+)"')
_LD = re.compile(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', re.S)
_ISO_DUR = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?")


def ivoox_program_id(ch: Channel) -> str | None:
    for text in (ch.link, ch.feed_url):
        m = re.search(r"_sq_f(\d+)_", text or "") or re.search(r"feed_fg_f(\d+)", text or "")
        if m and "ivoox." in (text or "").lower():
            return m.group(1)
    return None


def ivoox_episode_id(e: Episode) -> str | None:
    for text in (e.guid, e.audio_url, e.link):
        m = re.search(r"ivoox\.com/(\d+)$", text or "") or re.search(r"_(?:mf|rf|md)_(\d+)_", text or "")
        if m:
            return m.group(1)
    return None


def needs_archive(ch: Channel) -> bool:
    """El RSS de iVoox está lleno: puede haber episodios más antiguos fuera."""
    return ivoox_program_id(ch) is not None and len(ch.episodes) >= IVOOX_FEED_CAP


def _iso_duration(text: str) -> float:
    m = _ISO_DUR.fullmatch((text or "").strip())
    if not m:
        return 0.0
    h, mi, se = (float(g) if g else 0.0 for g in m.groups())
    return h * 3600 + mi * 60 + se


def parse_ivoox_episode_page(html_text: str) -> dict:
    out: dict = {}
    m = _PUBDATE.search(html_text)
    if m:
        try:
            out["published"] = dt_parse(m.group(1))
        except ValueError:
            pass
    for block in _LD.findall(html_text):
        try:
            import json

            data = json.loads(block)
        except ValueError:
            continue
        items = data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and it.get("@type") == "PodcastEpisode":
                out["title"] = plain_text(str(it.get("name", "")), 500)
                out["duration"] = _iso_duration(str(it.get("duration", "")))
                out["description"] = plain_text(str(it.get("description", "")))
    return out


def dt_parse(text: str) -> float:
    import datetime as _dt

    return _dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00")).timestamp()


def load_channel_full(url: str, fetch: Fetch = http_fetch, known: list[str] | None = None,
                      archive: bool = True, progress=None, cancel=None, delay: float = 0.25) -> tuple[Channel, bool]:
    """RSS + (si iVoox lo ha llenado) episodios antiguos de las páginas del canal.

    Devuelve ``(canal, archivo_revisado)``. ``known`` son textos de episodios ya guardados
    (guid, audio o enlace) para no volver a leer sus páginas.
    """
    ch = load_channel(url, fetch)
    if not (archive and needs_archive(ch)):
        return ch, False
    ids = {i for i in (ivoox_episode_id(e) for e in ch.episodes) if i}
    for text in known or []:
        m = re.search(r"ivoox\.com/(\d+)(?:\s|$)", text) or re.search(r"_(?:mf|rf|md)_(\d+)_", text)
        if m:
            ids.add(m.group(1))
    ch.episodes.extend(ivoox_archive(ch, ids, fetch, progress=progress, cancel=cancel, delay=delay))
    return ch, not (cancel is not None and cancel.cancelled)


def ivoox_archive(ch: Channel, known_ids: set[str], fetch: Fetch = http_fetch, progress=None,
                  cancel=None, delay: float = 0.25, max_pages: int = 300) -> list[Episode]:
    """Episodios públicos del canal en iVoox que no están en ``known_ids`` (del más nuevo al más antiguo)."""
    import time as _time

    pid = ivoox_program_id(ch)
    if not pid:
        return []
    base = ch.link if re.search(r"_sq_f\d+_1\.html", ch.link or "") else f"https://www.ivoox.com/podcast_sq_f{pid}_1.html"
    found: list[tuple[str, str, str]] = []  # (id, enlace, título)
    seen: set[str] = set()
    for n in range(1, max_pages + 1):
        if cancel is not None and cancel.cancelled:
            break
        url = re.sub(r"_1\.html.*$", f"_{n}.html", base)
        try:
            _final, data = fetch(url)
        except MISError:
            if n == 1:
                raise
            break  # la página siguiente ya no existe
        items = _LIST_ITEM.findall(data.decode("utf-8", "replace"))
        fresh = [(i, href, html.unescape(t)) for href, i, t in items if i not in seen]
        if not fresh:
            break
        for i, href, title in fresh:
            seen.add(i)
            if i not in known_ids:
                found.append((i, "https://www.ivoox.com" + href, title))
        if progress:
            progress(tr("Buscando episodios antiguos en iVoox: página {v}", v=n))
        _time.sleep(delay)
    episodes: list[Episode] = []
    for k, (i, link, title) in enumerate(found, 1):
        if cancel is not None and cancel.cancelled:
            break
        info: dict = {}
        try:
            _final, data = fetch(link)
            info = parse_ivoox_episode_page(data.decode("utf-8", "replace"))
        except MISError:
            pass  # sin la página del episodio: se queda con el título del listado
        if progress:
            progress(tr("Leyendo episodios antiguos: {v} de {v2}", v=k, v2=len(found)))
        episodes.append(Episode(
            guid=f"https://www.ivoox.com/{i}",  # mismo formato que el guid del RSS: sin duplicados
            title=info.get("title") or plain_text(title, 500),
            published=info.get("published", 0.0),
            duration=info.get("duration", 0.0),
            audio_url=f"https://www.ivoox.com/episodio_mf_{i}_feed_1.mp3",
            link=link,
            description=info.get("description", ""),
        ))
        _time.sleep(delay)
    return episodes


__all__ = ["load_channel_full", "ivoox_archive", "needs_archive", "ivoox_episode_id", "ivoox_program_id", "IVOOX_FEED_CAP",
           "Channel", "Episode", "resolve_feed", "parse_feed", "load_channel", "ivoox_feed_url",
           "parse_duration", "parse_date", "plain_text"]
