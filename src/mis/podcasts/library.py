"""Biblioteca de podcasts: canales, episodios y transcripciones indexadas (SQLite + FTS5).

La búsqueda trabaja sobre fragmentos de unos 30 s (varios segmentos de Whisper
juntos) para que una frase partida entre dos segmentos se siga encontrando y cada
resultado lleve contexto suficiente. Los acentos y mayúsculas no cuentan
(``remove_diacritics``): «educacion» encuentra «Educación».
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from mis.podcasts.feeds import Channel

CHUNK_SECONDS = 30.0
LAUGHS_VERSION = '"yamnet-2"'  # análisis de risas anterior a la calibración: se rehace
SUMMARY_VERSION = '"v": 3'  # resúmenes con las indicaciones anteriores: se rehacen

# Estados de un episodio
NEW, QUEUED, DOWNLOADING, TRANSCRIBING, SUMMARIZING, INDEXED, ERROR = (
    "new", "queued", "downloading", "transcribing", "summarizing", "indexed", "error")
ACTIVE = (QUEUED, DOWNLOADING, TRANSCRIBING, SUMMARIZING)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS podcasts(
    id INTEGER PRIMARY KEY, feed_url TEXT UNIQUE NOT NULL, source_url TEXT, title TEXT, author TEXT,
    language TEXT, image TEXT, link TEXT, added_at REAL, checked_at REAL);
CREATE TABLE IF NOT EXISTS episodes(
    id INTEGER PRIMARY KEY, podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    guid TEXT NOT NULL, title TEXT, number INTEGER, published REAL, duration REAL, audio_url TEXT,
    link TEXT, description TEXT, status TEXT DEFAULT 'new', error TEXT DEFAULT '', local_audio TEXT DEFAULT '',
    model TEXT DEFAULT '', language TEXT DEFAULT '', indexed_at REAL, found_at REAL,
    UNIQUE(podcast_id, guid));
CREATE TABLE IF NOT EXISTS chunks(
    id INTEGER PRIMARY KEY, episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
    start REAL, end REAL, text TEXT);
CREATE INDEX IF NOT EXISTS chunks_episode ON chunks(episode_id, start);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, content='chunks', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
"""


@dataclass
class Podcast:
    id: int
    feed_url: str
    title: str
    author: str
    language: str
    image: str
    link: str
    checked_at: float
    episodes: int = 0
    indexed: int = 0
    archive_done: bool = False


@dataclass
class EpisodeRow:
    id: int
    podcast_id: int
    guid: str
    title: str
    number: int | None
    published: float
    duration: float
    audio_url: str
    link: str
    status: str
    error: str
    local_audio: str
    model: str
    language: str
    podcast_title: str = ""
    description: str = ""
    has_summary: bool = False
    has_laughs: bool = False
    summary_error: str = ""
    likes: int | None = None
    listens: int | None = None
    comments: int | None = None
    size: int | None = None
    keep_audio: bool = False
    transcript_end: float = 0.0  # segundo final de lo transcrito (0 si no hay)

    @property
    def incomplete(self) -> bool:
        """Indexado, pero la transcripción acaba mucho antes que el audio (p. ej. mp3 cortado)."""
        return (self.status == INDEXED and self.duration > 120 and self.transcript_end > 0
                and self.transcript_end < 0.9 * self.duration)

    @property
    def size_estimate(self) -> tuple[int, bool]:
        """(bytes, exacto). Sin tamaño en el RSS se estima a 128 kbps, lo habitual en iVoox."""
        if self.size:
            return int(self.size), True
        return int(self.duration * 16000), False

    @property
    def active(self) -> bool:
        return self.status in ACTIVE


@dataclass
class Hit:
    episode_id: int
    podcast_title: str
    episode_title: str
    number: int | None
    published: float
    start: float
    end: float
    snippet: str
    audio_url: str
    local_audio: str


def chunk_segments(segments: list[dict], seconds: float = CHUNK_SECONDS) -> list[tuple[float, float, str]]:
    """Agrupa segmentos consecutivos en fragmentos de ~``seconds`` sin partir segmentos."""
    out: list[tuple[float, float, str]] = []
    cur: list[str] = []
    start = end = 0.0
    for s in segments:
        text = str(s.get("text", "")).strip()
        if not text:
            continue
        s0, s1 = float(s.get("start", 0)), float(s.get("end", 0))
        if cur and s1 - start > seconds:
            out.append((start, end, " ".join(cur)))
            cur = []
        if not cur:
            start = s0
        cur.append(text)
        end = s1
    if cur:
        out.append((start, end, " ".join(cur)))
    return out


_TOKEN = re.compile(r'"([^"]*)"|(\S+)')


def fts_query(text: str) -> str:
    """Convierte lo que escribe el usuario en una consulta FTS5 segura.

    Palabras sueltas = todas deben aparecer en el fragmento. ``"entre comillas"`` =
    frase exacta. ``palabra*`` = prefijo. ``-palabra`` = excluir. Nunca se pasa
    sintaxis FTS sin escapar.
    """
    terms: list[str] = []
    excluded: list[str] = []
    for phrase, word in _TOKEN.findall(text or ""):
        if phrase:
            words = re.findall(r"\w+", phrase)
            if words:
                terms.append('"' + " ".join(words) + '"')
            continue
        neg = word.startswith("-") and len(word) > 1
        prefix = word.endswith("*")
        for i, w in enumerate(re.findall(r"\w+", word)):
            q = f'"{w}"' + ("*" if prefix and i == len(re.findall(r"\w+", word)) - 1 else "")
            (excluded if neg else terms).append(q)
    if not terms:
        return ""
    q = " AND ".join(terms)
    for e in excluded:
        q += f" NOT {e}"
    return q


class Library:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(podcasts)")}
        if "archive_done" not in cols:  # v0.9.2: episodios antiguos de iVoox fuera del RSS
            self.db.execute("ALTER TABLE podcasts ADD COLUMN archive_done INTEGER DEFAULT 0")
        ecols = {r["name"] for r in self.db.execute("PRAGMA table_info(episodes)")}
        for col in ("summary", "summary_error", "laughs"):  # v0.10: resúmenes y risas
            if col not in ecols:
                self.db.execute(f"ALTER TABLE episodes ADD COLUMN {col} TEXT DEFAULT ''")
        for col in ("likes", "comments", "listens", "size", "keep_audio"):  # v0.11: iVoox, tamaño, conservar mp3
            if col not in ecols:
                self.db.execute(f"ALTER TABLE episodes ADD COLUMN {col} INTEGER")
        self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS summary_fts USING fts5("
                        "episode_id UNINDEXED, text, tokenize='unicode61 remove_diacritics 2')")
        self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()

    # --- canales --------------------------------------------------------
    def upsert_channel(self, ch: Channel, source_url: str = "") -> tuple[int, int]:
        """Guarda el canal y sus episodios. Devuelve ``(podcast_id, episodios nuevos)``."""
        now = time.time()
        with self._lock, self.db:
            row = self.db.execute("SELECT id FROM podcasts WHERE feed_url=?", (ch.feed_url,)).fetchone()
            if row:
                pid = row["id"]
                self.db.execute(
                    "UPDATE podcasts SET title=?, author=?, language=?, image=?, link=?, checked_at=? WHERE id=?",
                    (ch.title, ch.author, ch.language, ch.image, ch.link, now, pid))
            else:
                pid = self.db.execute(
                    "INSERT INTO podcasts(feed_url, source_url, title, author, language, image, link, added_at, checked_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (ch.feed_url, source_url, ch.title, ch.author, ch.language, ch.image, ch.link, now, now)).lastrowid
            new = 0
            new_ids: list[int] = []
            for e in ch.episodes:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO episodes(podcast_id, guid, title, number, published, duration, audio_url,"
                    " link, description, found_at, size) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, e.guid, e.title, e.number, e.published, e.duration, e.audio_url, e.link, e.description, now,
                     getattr(e, "size", 0) or None))
                if cur.rowcount:
                    new += 1
                    new_ids.append(cur.lastrowid)
                else:  # el enlace del audio puede cambiar (iVoox firma las URL)
                    self.db.execute(
                        "UPDATE episodes SET title=?, audio_url=?, duration=CASE WHEN ?>0 THEN ? ELSE duration END,"
                        " size=CASE WHEN ?>0 THEN ? ELSE size END WHERE podcast_id=? AND guid=?",
                        (e.title, e.audio_url, e.duration, e.duration, getattr(e, "size", 0), getattr(e, "size", 0),
                         pid, e.guid))
        if getattr(ch, "stats", None):
            self.set_stats(pid, ch.stats)
        self.last_new_ids = new_ids  # para indexar automáticamente los episodios nuevos
        return pid, new

    def set_stats(self, pid: int, stats: dict) -> int:
        """Guarda «me gusta», comentarios y escuchas de iVoox (id de iVoox → tupla). Devuelve cuántos."""
        if not stats:
            return 0
        import re as _re

        with self._lock, self.db:
            rows = self.db.execute("SELECT id, guid, audio_url, link FROM episodes WHERE podcast_id=?", (pid,)).fetchall()
            n = 0
            for r in rows:
                iid = None
                for text in (r["guid"], r["audio_url"], r["link"]):
                    m = _re.search(r"ivoox\.com/(\d+)$", text or "") or _re.search(r"_(?:mf|rf|md)_(\d+)_", text or "")
                    if m:
                        iid = m.group(1)
                        break
                if iid in stats:
                    likes, comments, listens = stats[iid]
                    self.db.execute("UPDATE episodes SET likes=?, comments=?, listens=? WHERE id=?",
                                    (likes, comments, listens, r["id"]))
                    n += 1
        return n

    def podcasts(self) -> list[Podcast]:
        with self._lock:
            rows = self.db.execute(
                "SELECT p.*, COUNT(e.id) AS n, SUM(e.status='indexed') AS ix FROM podcasts p"
                " LEFT JOIN episodes e ON e.podcast_id=p.id GROUP BY p.id ORDER BY p.title COLLATE NOCASE").fetchall()
        return [Podcast(r["id"], r["feed_url"], r["title"], r["author"] or "", r["language"] or "", r["image"] or "",
                        r["link"] or "", r["checked_at"] or 0, r["n"] or 0, r["ix"] or 0,
                        bool(r["archive_done"])) for r in rows]

    def podcast(self, pid: int) -> Podcast | None:
        return next((p for p in self.podcasts() if p.id == pid), None)

    def mark_archive_done(self, pid: int) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE podcasts SET archive_done=1 WHERE id=?", (pid,))

    def guids(self, feed_url: str) -> list[str]:
        with self._lock:
            rows = self.db.execute("SELECT e.guid, e.audio_url, e.link FROM episodes e JOIN podcasts p ON p.id=e.podcast_id"
                                   " WHERE p.feed_url=?", (feed_url,)).fetchall()
        return [" ".join((r["guid"] or "", r["audio_url"] or "", r["link"] or "")) for r in rows]

    def remove_podcast(self, pid: int) -> None:
        with self._lock, self.db:
            self.db.execute("DELETE FROM chunks WHERE episode_id IN (SELECT id FROM episodes WHERE podcast_id=?)", (pid,))
            self.db.execute("DELETE FROM summary_fts WHERE episode_id IN (SELECT id FROM episodes WHERE podcast_id=?)",
                            (pid,))
            self.db.execute("DELETE FROM episodes WHERE podcast_id=?", (pid,))
            self.db.execute("DELETE FROM podcasts WHERE id=?", (pid,))

    # --- episodios --------------------------------------------------------
    def _episode(self, r: sqlite3.Row) -> EpisodeRow:
        return EpisodeRow(r["id"], r["podcast_id"], r["guid"], r["title"] or "", r["number"], r["published"] or 0,
                          r["duration"] or 0, r["audio_url"] or "", r["link"] or "", r["status"] or NEW,
                          r["error"] or "", r["local_audio"] or "", r["model"] or "", r["language"] or "",
                          r["ptitle"] if "ptitle" in r.keys() else "", r["description"] or "",
                          SUMMARY_VERSION in (r["summary"] or ""), LAUGHS_VERSION in (r["laughs"] or ""), r["summary_error"] or "",
                          r["likes"], r["listens"], r["comments"], r["size"], bool(r["keep_audio"]),
                          float(r["tend"] or 0) if "tend" in r.keys() else 0.0)

    def episodes(self, pid: int | None = None) -> list[EpisodeRow]:
        sql = ("SELECT e.*, p.title AS ptitle, (SELECT MAX(end) FROM chunks c WHERE c.episode_id=e.id) AS tend"
               " FROM episodes e JOIN podcasts p ON p.id=e.podcast_id")
        args: tuple = ()
        if pid is not None:
            sql += " WHERE e.podcast_id=?"
            args = (pid,)
        with self._lock:
            rows = self.db.execute(sql + " ORDER BY e.published DESC, e.id DESC", args).fetchall()
        return [self._episode(r) for r in rows]

    def episode(self, eid: int) -> EpisodeRow | None:
        with self._lock:
            r = self.db.execute("SELECT e.*, p.title AS ptitle, (SELECT MAX(end) FROM chunks c WHERE c.episode_id=e.id)"
                                " AS tend FROM episodes e JOIN podcasts p ON p.id=e.podcast_id WHERE e.id=?",
                                (eid,)).fetchone()
        return self._episode(r) if r else None

    def set_status(self, eid: int, status: str, error: str = "", **fields) -> None:
        cols = ["status=?", "error=?"]
        vals: list = [status, error]
        for k, v in fields.items():
            if k not in ("local_audio", "model", "language", "indexed_at"):
                raise ValueError(k)
            cols.append(f"{k}=?")
            vals.append(v)
        with self._lock, self.db:
            self.db.execute(f"UPDATE episodes SET {', '.join(cols)} WHERE id=?", (*vals, eid))

    def reset_interrupted(self) -> list[int]:
        """Al abrir: los episodios que estaban en marcha vuelven a la cola (en orden)."""
        with self._lock, self.db:
            rows = self.db.execute("SELECT id FROM episodes WHERE status IN (?,?,?,?) ORDER BY published DESC",
                                   ACTIVE).fetchall()
            self.db.execute("UPDATE episodes SET status=? WHERE status IN (?,?)", (QUEUED, DOWNLOADING, TRANSCRIBING))
            self.db.execute("UPDATE episodes SET status=? WHERE status=?", (QUEUED, SUMMARIZING))
        return [r["id"] for r in rows]

    def store_transcript(self, eid: int, segments: list[dict], model: str, language: str) -> int:
        chunks = chunk_segments(segments)
        with self._lock, self.db:
            self.db.execute("DELETE FROM chunks WHERE episode_id=?", (eid,))
            self.db.executemany("INSERT INTO chunks(episode_id, start, end, text) VALUES (?,?,?,?)",
                                [(eid, a, b, t) for a, b, t in chunks])
            self.db.execute("UPDATE episodes SET status=?, error='', model=?, language=?, indexed_at=? WHERE id=?",
                            (INDEXED, model, language, time.time(), eid))
        return len(chunks)

    def set_summary(self, eid: int, data: dict, text: str) -> None:
        import json

        with self._lock, self.db:
            self.db.execute("UPDATE episodes SET summary=?, summary_error='' WHERE id=?",
                            (json.dumps(data, ensure_ascii=False), eid))
            self.db.execute("DELETE FROM summary_fts WHERE episode_id=?", (eid,))
            self.db.execute("INSERT INTO summary_fts(episode_id, text) VALUES (?, ?)", (eid, text))

    def reset_episode(self, eid: int) -> None:
        """Sin transcripción, resumen ni risas: listo para volver a indexar."""
        with self._lock, self.db:
            self.db.execute("DELETE FROM chunks WHERE episode_id=?", (eid,))
            self.db.execute("DELETE FROM summary_fts WHERE episode_id=?", (eid,))
            self.db.execute("UPDATE episodes SET status=?, error='', summary='', summary_error='', laughs='',"
                            " indexed_at=NULL WHERE id=?", (NEW, eid))

    def set_keep_audio(self, eid: int, keep: bool) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE episodes SET keep_audio=? WHERE id=?", (1 if keep else 0, eid))

    def set_size(self, eid: int, size: int) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE episodes SET size=? WHERE id=?", (size, eid))

    def set_summary_error(self, eid: int, message: str) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE episodes SET summary_error=? WHERE id=?", (message[:500], eid))

    def set_laughs(self, eid: int, data: dict) -> None:
        import json

        with self._lock, self.db:
            self.db.execute("UPDATE episodes SET laughs=? WHERE id=?", (json.dumps(data), eid))

    def summary(self, eid: int) -> dict | None:
        return self._json_col(eid, "summary")

    def laughs(self, eid: int) -> dict | None:
        return self._json_col(eid, "laughs")

    def _json_col(self, eid: int, col: str) -> dict | None:
        import json

        with self._lock:
            r = self.db.execute(f"SELECT {col} FROM episodes WHERE id=?", (eid,)).fetchone()
        try:
            return json.loads(r[0]) if r and r[0] else None
        except ValueError:
            return None

    def transcript(self, eid: int) -> list[tuple[float, float, str]]:
        with self._lock:
            rows = self.db.execute("SELECT start, end, text FROM chunks WHERE episode_id=? ORDER BY start", (eid,)).fetchall()
        return [(r["start"], r["end"], r["text"]) for r in rows]

    # --- búsqueda --------------------------------------------------------
    def search(self, text: str, pid: int | None = None, limit: int = 500) -> list[Hit]:
        q = fts_query(text)
        if not q:
            return []
        sql = ("SELECT c.episode_id, c.start, c.end, snippet(chunks_fts, 0, '[', ']', '…', 24) AS snip,"
               " e.title AS etitle, e.number, e.published, e.audio_url, e.local_audio, p.title AS ptitle"
               " FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid JOIN episodes e ON e.id=c.episode_id"
               " JOIN podcasts p ON p.id=e.podcast_id WHERE chunks_fts MATCH ?")
        args: list = [q]
        if pid is not None:
            sql += " AND e.podcast_id=?"
            args.append(pid)
        sql += " ORDER BY e.published DESC, c.start LIMIT ?"
        args.append(limit)
        with self._lock:
            try:
                rows = self.db.execute(sql, args).fetchall()
            except sqlite3.OperationalError:
                return []
        hits = [Hit(r["episode_id"], r["ptitle"], r["etitle"], r["number"], r["published"] or 0, r["start"], r["end"],
                    r["snip"], r["audio_url"] or "", r["local_audio"] or "") for r in rows]
        # Coincidencias en los resúmenes: un resultado por episodio con start = -1
        sql = ("SELECT s.episode_id, snippet(summary_fts, 1, '[', ']', '…', 24) AS snip, e.title AS etitle,"
               " e.number, e.published, e.audio_url, e.local_audio, p.title AS ptitle FROM summary_fts s"
               " JOIN episodes e ON e.id=s.episode_id JOIN podcasts p ON p.id=e.podcast_id WHERE summary_fts MATCH ?")
        args = [q]
        if pid is not None:
            sql += " AND e.podcast_id=?"
            args.append(pid)
        with self._lock:
            try:
                rows = self.db.execute(sql + " ORDER BY e.published DESC", args).fetchall()
            except sqlite3.OperationalError:
                rows = []
        summ = [Hit(r["episode_id"], r["ptitle"], r["etitle"], r["number"], r["published"] or 0, -1.0, -1.0,
                    r["snip"], r["audio_url"] or "", r["local_audio"] or "") for r in rows]
        return sorted(summ + hits, key=lambda h: (-h.published, h.episode_id, h.start))

    def stats(self) -> dict:
        with self._lock:
            r = self.db.execute(
                "SELECT COUNT(*) AS n, SUM(status='indexed') AS ix, SUM(CASE WHEN status='indexed' THEN duration ELSE 0 END) AS secs,"
                " SUM(status IN ('queued','downloading','transcribing','summarizing')) AS active FROM episodes").fetchone()
        return {"episodes": r["n"] or 0, "indexed": r["ix"] or 0, "hours": (r["secs"] or 0) / 3600,
                "active": r["active"] or 0}


__all__ = ["Library", "Podcast", "EpisodeRow", "Hit", "chunk_segments", "fts_query",
           "NEW", "QUEUED", "DOWNLOADING", "TRANSCRIBING", "SUMMARIZING", "INDEXED", "ERROR", "ACTIVE"]
