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


__all__ = ["Channel", "Episode", "resolve_feed", "parse_feed", "load_channel", "ivoox_feed_url",
           "parse_duration", "parse_date", "plain_text"]
