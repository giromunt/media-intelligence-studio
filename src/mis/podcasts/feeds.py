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
    size: int = 0  # bytes del mp3 según el RSS (0 = desconocido)


@dataclass
class Channel:
    feed_url: str
    title: str
    author: str = ""
    language: str = ""
    image: str = ""
    link: str = ""
    episodes: list[Episode] = field(default_factory=list)
    stats: dict = field(default_factory=dict)  # id de iVoox → (me gusta, comentarios, escuchas)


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
            size=_size(enc.get("length", "")),
        ))
    return channel


def _size(text: str) -> int:
    """Tamaño del ``enclosure``. Algunos RSS ponen 0 o 1: se tratan como desconocidos."""
    t = (text or "").strip()
    return int(t) if t.isdigit() and int(t) > 100_000 else 0


def load_channel(url: str, fetch: Fetch = http_fetch) -> Channel:
    feed_url, data = resolve_feed(url, fetch)
    return parse_feed(data, feed_url)


# --- Archivo de iVoox: episodios que ya no caben en el RSS ---------------------------
# El RSS público de iVoox solo lleva los episodios más recientes: 250 en unos canales,
# 100 o menos en otros (Coffee Break: 100 de 896). Los anteriores siguen publicados en
# las páginas del canal (20 por página) y su audio público está en la misma dirección
# que usa el RSS (``…_mf_<id>_feed_1.mp3``).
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
    """Canal con archivo fuera del RSS: iVoox (sus páginas) o RTVE (RSS por páginas).

    El tope del RSS de iVoox cambia de un canal a otro, así que no se puede saber por el
    número de episodios: se compara siempre con las páginas del canal.
    """
    return ivoox_program_id(ch) is not None or rtve_program_id(ch) is not None


# --- RTVE: el RSS de la API solo da 20 audios, pero admite páginas -------------------
_RTVE_FEED = re.compile(r"rtve\.es/api/programas/(\d+)/audios\.rss", re.I)
RTVE_PAGE_SIZE = 60


def rtve_program_id(ch: Channel) -> str | None:
    m = _RTVE_FEED.search(ch.feed_url or "")
    return m.group(1) if m else None


def rtve_archive(ch: Channel, fetch: Fetch = http_fetch, progress=None, cancel=None, delay: float = 0.25,
                 max_pages: int = 200) -> list[Episode]:
    """Audios de RTVE que no están en el RSS de 20: ``audios.rss?page=N&size=60``."""
    import time as _time

    pid = rtve_program_id(ch)
    if not pid:
        return []
    seen = {e.guid for e in ch.episodes}
    out: list[Episode] = []
    for n in range(1, max_pages + 1):
        if cancel is not None and cancel.cancelled:
            break
        url = f"https://www.rtve.es/api/programas/{pid}/audios.rss?page={n}&size={RTVE_PAGE_SIZE}"
        try:
            _final, data = fetch(url)
            page = parse_feed(data, ch.feed_url).episodes
        except MISError:
            if n == 1:
                raise
            break
        fresh = [e for e in page if e.guid not in seen]
        for e in fresh:
            seen.add(e.guid)
            out.append(e)
        if progress:
            progress(tr("Leyendo el archivo del programa: página {v}", v=n))
        if len(page) < RTVE_PAGE_SIZE or (page and not fresh and n > 1):
            break
        _time.sleep(delay)
    return out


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
                      archive: bool = True, progress=None, cancel=None, delay: float = 0.25,
                      stats: bool = True) -> tuple[Channel, bool]:
    """RSS + escuchas y «me gusta» de iVoox + los episodios antiguos que el RSS no trae.

    iVoox: se compara con las páginas del canal y se añade lo que falta (cada vez, porque
    esas páginas se leen igualmente para las cifras). RTVE: se lee el RSS por páginas
    solo si ``archive``.

    Devuelve ``(canal, archivo_revisado)``. ``known`` son textos de episodios ya guardados
    (guid, audio o enlace) para no volver a leer sus páginas. Las cifras quedan en
    ``canal.stats`` (id de iVoox → (me gusta, comentarios, escuchas)). Si las páginas del
    canal no se pueden leer, el RSS sigue valiendo.
    """
    ch = load_channel(url, fetch)
    if rtve_program_id(ch):
        if not archive:
            return ch, False
        try:
            ch.episodes.extend(rtve_archive(ch, fetch, progress, cancel, delay))
        except MISError:
            return ch, False  # sin archivo: el RSS sigue valiendo
        return ch, not (cancel is not None and cancel.cancelled)
    listing: list[dict] | None = None
    if ivoox_program_id(ch) and (stats or archive):
        try:
            listing = ivoox_listing(ch, fetch, progress, cancel, delay)
            ch.stats = {it["id"]: (it["likes"], it["comments"], it["listens"]) for it in listing}
        except MISError:
            listing = None
    if listing is None:
        return ch, False
    # Lo que está en las páginas del canal y no en el RSS ni en la biblioteca. Si ya
    # está todo, no se lee ninguna página más.
    ids = {i for i in (ivoox_episode_id(e) for e in ch.episodes) if i}
    for text in known or []:
        m = re.search(r"ivoox\.com/(\d+)(?:\s|$)", text) or re.search(r"_(?:mf|rf|md)_(\d+)_", text)
        if m:
            ids.add(m.group(1))
    ch.episodes.extend(ivoox_archive(ch, ids, fetch, progress=progress, cancel=cancel, delay=delay,
                                     listing=listing))
    return ch, not (cancel is not None and cancel.cancelled)


_STAT = re.compile(r'<div class="(?:[^"]*\s)?stat"[^>]*>.*?<span class="text-gray"[^>]*>\s*([^<]+?)\s*</span>', re.S)


def parse_count(text: str | None) -> int | None:
    """«158» → 158, «8.7k» → 8700, «15,8k» → 15800, «1.2M» → 1200000."""
    t = (text or "").strip().lower().replace(" ", "")
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)([km]?)", t)
    if not m:
        return None
    num = float(m.group(1).replace(",", "."))
    if not m.group(2) and re.fullmatch(r"\d{1,3}([.,]\d{3})+", t):  # «1.234» = mil doscientos
        num = float(re.sub(r"[.,]", "", t))
    return int(round(num * {"": 1, "k": 1000, "m": 1_000_000}[m.group(2)]))


def parse_listing(html_text: str) -> list[dict]:
    """Episodios de una página de canal de iVoox con sus «me gusta», comentarios y escuchas."""
    heads = list(_LIST_ITEM.finditer(html_text))
    out = []
    for k, m in enumerate(heads):
        block = html_text[m.end(): heads[k + 1].start() if k + 1 < len(heads) else len(html_text)]
        values = [parse_count(v) for v in _STAT.findall(block)]
        likes, comments, listens = (values + [None, None, None])[:3]
        out.append({"id": m.group(2), "link": "https://www.ivoox.com" + m.group(1),
                    "title": html.unescape(m.group(3)), "likes": likes, "comments": comments, "listens": listens})
    return out


def ivoox_listing(ch: Channel, fetch: Fetch = http_fetch, progress=None, cancel=None, delay: float = 0.25,
                  max_pages: int = 300) -> list[dict]:
    """Todas las páginas del canal en iVoox (20 episodios por página), del más nuevo al más antiguo."""
    import time as _time

    pid = ivoox_program_id(ch)
    if not pid:
        return []
    base = ch.link if re.search(r"_sq_f\d+_1\.html", ch.link or "") else f"https://www.ivoox.com/podcast_sq_f{pid}_1.html"
    items: list[dict] = []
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
        fresh = [it for it in parse_listing(data.decode("utf-8", "replace")) if it["id"] not in seen]
        if not fresh:
            break
        for it in fresh:
            seen.add(it["id"])
            items.append(it)
        if progress:
            progress(tr("Leyendo el canal en iVoox: página {v}", v=n))
        _time.sleep(delay)
    return items


def ivoox_archive(ch: Channel, known_ids: set[str], fetch: Fetch = http_fetch, progress=None,
                  cancel=None, delay: float = 0.25, max_pages: int = 300,
                  listing: list[dict] | None = None) -> list[Episode]:
    """Episodios públicos del canal en iVoox que no están en ``known_ids`` (del más nuevo al más antiguo)."""
    import time as _time

    if listing is None:
        listing = ivoox_listing(ch, fetch, progress, cancel, delay, max_pages)
    found = [(it["id"], it["link"], it["title"]) for it in listing if it["id"] not in known_ids]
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


__all__ = ["parse_count", "parse_listing", "ivoox_listing", "load_channel_full", "ivoox_archive", "needs_archive", "rtve_archive", "rtve_program_id", "ivoox_episode_id", "ivoox_program_id", "IVOOX_FEED_CAP",
           "Channel", "Episode", "resolve_feed", "parse_feed", "load_channel", "ivoox_feed_url",
           "parse_duration", "parse_date", "plain_text"]
