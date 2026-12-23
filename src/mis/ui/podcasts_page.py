"""Módulo de podcasts: canales de iVoox (o RSS), indexado con Whisper y buscador.

Flujo: pegar el enlace del canal → lista de episodios → marcar cuáles indexar →
la cola descarga y transcribe en segundo plano → buscar una palabra o frase →
doble clic en un resultado para escucharlo desde ese minuto.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QSlider,
                               QSplitter, QTabWidget, QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from mis.core.errors import MISError
from mis.engines import fastwhisper
from mis.i18n import tr
from mis.podcasts import feeds, indexer
from mis.podcasts.library import (DOWNLOADING, ERROR, INDEXED, NEW, QUEUED, SUMMARIZING, TRANSCRIBING,
                                  EpisodeRow, Library)
from mis.podcasts.summary import clock
from mis.podcasts.queue import PodcastQueue

log = logging.getLogger(__name__)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    HAS_AUDIO = True
except ImportError:  # pragma: no cover
    HAS_AUDIO = False

# Tiempo de transcripción por hora de audio en una CPU normal (orientativo, int8).
SPEED = {"tiny": 0.1, "base": 0.2, "small": 0.35, "medium": 1.35, "large-v3": 3.0, "turbo": 1.2}
SUMMARY_SPEED = 0.15  # resumen con Ollama (modelo de 4B en CPU), por hora de audio
LAUGH_SPEED = 0.05  # detección de risas, por hora de audio
ROLE_EP = Qt.ItemDataRole.UserRole
ROLE_START = Qt.ItemDataRole.UserRole + 1
ROLE_SORT = Qt.ItemDataRole.UserRole + 5


def count_text(n: int | None) -> str:
    """Cifras de iVoox como en la web: 158 · 8,7k · 1,2M."""
    if n is None:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".", ",")
    if n >= 1000:
        return f"{n / 1000:.1f}k".replace(".", ",").replace(",0k", "k")
    return str(n)


def size_text(n: int | None, exact: bool = True) -> str:
    if not n:
        return ""
    mb = n / 1_000_000
    text = f"{mb / 1000:.1f} GB".replace(".", ",") if mb >= 1000 else f"{mb:.0f} MB"
    return text if exact else "~" + text


class _EpisodeItem(QTreeWidgetItem):
    """Fecha, duración, escuchas y «me gusta» se ordenan por su valor, no por el texto."""

    def __lt__(self, other) -> bool:  # noqa: D401
        col = self.treeWidget().sortColumn() if self.treeWidget() else 0
        a, b = self.data(col, ROLE_SORT), other.data(col, ROLE_SORT)
        if a is not None and b is not None:
            return a < b
        return self.text(col).lower() < other.text(col).lower()


def hms(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def hours_text(hours: float) -> str:
    if hours <= 0:
        return tr("{v} min", v=0)
    return tr("{v} min", v=max(1, round(hours * 60))) if hours < 1 else tr("{v:.1f} h", v=hours)


def date_text(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d/%m/%Y") if ts else ""


def status_text(ep: EpisodeRow) -> str:
    if ep.status == INDEXED:
        extras = ([tr("resumen")] if ep.has_summary else []) + ([tr("risas")] if ep.has_laughs else [])
        return " · ".join([tr("Indexado")] + extras)
    return {NEW: "", QUEUED: tr("En cola"), DOWNLOADING: tr("Descargando"), TRANSCRIBING: tr("Transcribiendo"),
            SUMMARIZING: tr("Resumiendo"), ERROR: tr("Error")}.get(ep.status, ep.status)


class LaughCurve(QWidget):
    """Risas a lo largo del episodio (una barra por minuto). Clic para escuchar ese minuto."""
    seek = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.curve: list[float] = []
        self.moments: list[dict] = []
        self.bin = 60.0
        self.setMinimumHeight(54)
        self.setMaximumHeight(70)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_data(self, data: dict | None) -> None:
        self.curve = list((data or {}).get("curve") or [])
        self.moments = list((data or {}).get("moments") or [])
        self.bin = float((data or {}).get("bin") or 60.0)
        self.setVisible(bool(self.curve))
        self.update()

    def _t(self, x: float) -> float:
        return max(0.0, x / max(1, self.width()) * len(self.curve) * self.bin)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.curve:
            self.seek.emit(self._t(e.position().x()))

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self.curve:
            self.setToolTip(tr("Escuchar desde {v}", v=clock(self._t(e.position().x()))))

    def paintEvent(self, _e) -> None:  # noqa: N802
        if not self.curve:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height() - 14
        top = max(max(self.curve), 0.05)
        bw = w / len(self.curve)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#c9cfe0"))
        for i, v in enumerate(self.curve):
            bh = max(1.0, v / top * (h - 2))
            p.drawRect(int(i * bw), int(h - bh), max(1, int(bw) - 1), int(bh))
        total = len(self.curve) * self.bin
        p.setBrush(QColor("#e8590c"))
        for m in self.moments:
            x = m["start"] / total * w
            p.drawEllipse(int(x) - 3, int(h) + 4, 7, 7)
        p.setPen(QColor("#6b7280"))
        p.drawText(0, int(h) + 13, "0:00")
        end = clock(total)
        p.drawText(w - p.fontMetrics().horizontalAdvance(end) - 2, int(h) + 13, end)
        p.end()


class _Call(QThread):
    """Tarea en segundo plano (leer un RSS) con progreso y resultado por señal."""
    done = Signal(object, object)  # resultado, error
    progress = Signal(str)

    def __init__(self, fn, parent=None, with_progress: bool = False) -> None:
        super().__init__(parent)
        self.fn = fn
        self.with_progress = with_progress

    def run(self) -> None:
        try:
            result = self.fn(self.progress.emit) if self.with_progress else self.fn()
            self.done.emit(result, None)
        except Exception as exc:  # noqa: BLE001
            self.done.emit(None, exc)


class AudioBar(QFrame):
    """Reproductor de audio sencillo: archivo local o, si se borró, el enlace del episodio."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        self.title = QLabel(tr("Haz doble clic en un resultado para escucharlo"))
        self.title.setObjectName("Muted")
        self.title.setMinimumWidth(120)
        self.play = QPushButton(tr("Reproducir"))
        self.back = QPushButton("−15 s")
        self.fwd = QPushButton("+15 s")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.time = QLabel("0:00 / 0:00")
        self.time.setObjectName("Muted")
        for w in (self.play, self.back, self.fwd, self.slider):
            w.setEnabled(False)
        lay.addWidget(self.title, 2)
        lay.addWidget(self.back)
        lay.addWidget(self.play)
        lay.addWidget(self.fwd)
        lay.addWidget(self.slider, 3)
        lay.addWidget(self.time)
        self.media = None
        self._pending_seek: float | None = None
        self._dragging = False
        if HAS_AUDIO:
            self.media = QMediaPlayer(self)
            self.out = QAudioOutput(self)
            self.media.setAudioOutput(self.out)
            self.media.positionChanged.connect(self._pos)
            self.media.durationChanged.connect(lambda ms: self.slider.setRange(0, int(ms)))
            self.media.mediaStatusChanged.connect(self._status)
            self.media.playbackStateChanged.connect(self._state)
            self.media.errorOccurred.connect(lambda _e, text: self.title.setText(tr("No se puede reproducir: {v}", v=text)))
        self.play.clicked.connect(self.toggle)
        self.back.clicked.connect(lambda: self.seek(self.position() - 15))
        self.fwd.clicked.connect(lambda: self.seek(self.position() + 15))
        self.slider.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.slider.sliderReleased.connect(self._released)

    def position(self) -> float:
        return self.media.position() / 1000 if self.media else 0.0

    def open(self, ep: EpisodeRow, start: float) -> None:
        if not self.media:
            self.title.setText(tr("El reproductor no está disponible en esta instalación de Qt"))
            return
        local = ep.local_audio and Path(ep.local_audio).is_file()
        # En línea, el enlace de escucha de iVoox (el del RSS pasa por un servidor de anuncios
        # que a veces corta el audio: «Demuxing failed» a mitad de episodio)
        url = QUrl.fromLocalFile(ep.local_audio) if local else QUrl(indexer.audio_urls(ep)[0])
        where = "" if local else tr(" · en línea")
        label = f"{ep.podcast_title} · {ep.title}"
        self.title.setText(label + where)
        self.title.setToolTip(label)
        if self.media.source() != url:
            self._pending_seek = start
            self.media.setSource(url)
        else:
            self.seek(start)
        self.media.play()
        for w in (self.play, self.back, self.fwd, self.slider):
            w.setEnabled(True)

    def seek(self, seconds: float) -> None:
        if self.media:
            self.media.setPosition(int(max(0.0, seconds) * 1000))

    def toggle(self) -> None:
        if not self.media:
            return
        if self.media.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.media.pause()
        else:
            self.media.play()

    def stop(self) -> None:
        if self.media:
            self.media.stop()

    def _released(self) -> None:
        self._dragging = False
        self.seek(self.slider.value() / 1000)

    def _pos(self, ms: int) -> None:
        if not self._dragging:
            self.slider.setValue(int(ms))
        self.time.setText(f"{hms(ms / 1000)} / {hms(self.media.duration() / 1000)}")

    def _status(self, status) -> None:
        if self._pending_seek is not None and status in (QMediaPlayer.MediaStatus.LoadedMedia,
                                                         QMediaPlayer.MediaStatus.BufferedMedia):
            start, self._pending_seek = self._pending_seek, None
            self.seek(start)

    def _state(self, state) -> None:
        self.play.setText(tr("Pausa") if state == QMediaPlayer.PlaybackState.PlayingState else tr("Reproducir"))


class PodcastsPage(QWidget):
    counts_changed = Signal()
    notify = Signal(str)  # avisos para la barra de estado de la ventana

    def __init__(self, settings_provider, other_busy=lambda: False, parent=None) -> None:
        super().__init__(parent)
        self.settings_provider = settings_provider
        settings = settings_provider()
        self.lib = Library(indexer.library_path(settings))
        self.queue = PodcastQueue(self.lib, settings_provider, other_busy)
        self.queue.progress.connect(self._on_progress)
        self.queue.changed.connect(self._on_changed)
        self.queue.idle.connect(self._refresh_all)
        self._progress: dict[int, tuple[float, str]] = {}
        self._calls: list[_Call] = []
        from mis.core.cancel import CancelToken

        self._net_cancel = CancelToken()  # se cancela al cerrar para no esperar a la lectura de iVoox
        self._dl_cancel: CancelToken | None = None  # descarga de mp3 en marcha (solo descargar)
        self._items: dict[int, QTreeWidgetItem] = {}
        self._laughs_ok = False
        self._detail_ep: int | None = None
        self._build()
        self._reload_channels()
        self._run(lambda: indexer.export_existing(self.lib, settings_provider()), lambda *_: None)
        if settings.podcast_check_on_start and self.lib.podcasts():
            # Al abrir: episodios nuevos y cifras de iVoox, en segundo plano y sin prisa
            QTimer.singleShot(6000, lambda: self.refresh_channels(startup=True))
        resumed = self.lib.reset_interrupted()
        if resumed:
            self.queue.enqueue(resumed)
            self.status.setText(tr("Reanudando {v} episodio(s) que quedaron pendientes.", v=len(resumed)))

    # ------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        top = QHBoxLayout()
        self.url = QLineEdit()
        self.url.setPlaceholderText(tr("Pega el enlace de un canal de iVoox (o la dirección de su RSS) y pulsa Intro"))
        self.url.setClearButtonEnabled(True)
        self.url.returnPressed.connect(self.add_channel)
        add = QPushButton(tr("Añadir canal"))
        add.setProperty("kind", "primary")
        add.clicked.connect(self.add_channel)
        self.refresh_btn = QPushButton(tr("Buscar episodios nuevos"))
        self.refresh_btn.setToolTip(tr("Vuelve a leer el RSS de los canales para ver si hay episodios nuevos"))
        self.refresh_btn.clicked.connect(self.refresh_channels)
        top.addWidget(self.url, 1)
        top.addWidget(add)
        top.addWidget(self.refresh_btn)
        root.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        cap = QLabel(tr("Canales"))
        cap.setObjectName("SectionTitle")
        ll.addWidget(cap)
        self.channels = QListWidget()
        self.channels.currentItemChanged.connect(lambda *_: self._channel_selected())
        self.channels.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.channels.customContextMenuRequested.connect(self._channel_menu)
        ll.addWidget(self.channels, 1)
        self.stats = QLabel("")
        self.stats.setObjectName("Muted")
        self.stats.setWordWrap(True)
        ll.addWidget(self.stats)
        split.addWidget(left)

        self.tabs = QTabWidget()
        # --- Buscar
        search = QWidget()
        sl = QVBoxLayout(search)
        self.query = QLineEdit()
        self.query.setPlaceholderText(tr("Busca una palabra o frase en lo que se dice en los episodios"))
        self.query.setClearButtonEnabled(True)
        self.query.returnPressed.connect(self.run_search)
        self._search_timer = QTimer(self, singleShot=True, interval=350)
        self._search_timer.timeout.connect(self.run_search)
        self.query.textChanged.connect(lambda _t: self._search_timer.start())
        sl.addWidget(self.query)
        hint = QLabel(tr("Varias palabras: deben aparecer todas cerca. \"Entre comillas\": frase exacta. "
                         "palabra*: empieza por. -palabra: excluir. No distingue acentos ni mayúsculas."))
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        sl.addWidget(hint)
        self.results = QTreeWidget()
        self.results.setHeaderLabels([tr("Episodio / momento"), tr("Lo que se dice")])
        self.results.setWordWrap(True)
        self.results.setUniformRowHeights(False)
        self.results.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.results.header().setStretchLastSection(True)
        self.results.setColumnWidth(0, 330)
        self.results.itemDoubleClicked.connect(self._play_hit)
        sl.addWidget(self.results, 1)
        self.result_info = QLabel("")
        self.result_info.setObjectName("Muted")
        sl.addWidget(self.result_info)
        self.tabs.addTab(search, tr("Buscar"))
        # --- Episodios
        eps = QWidget()
        el = QVBoxLayout(eps)
        self.episodes = QTreeWidget()
        self.episodes.setRootIsDecorated(False)
        self.episodes.setHeaderLabels([tr("Episodio"), tr("Fecha"), tr("Duración"), tr("Estado"), tr("Escuchas"),
                                       tr("Me gusta"), tr("Tamaño")])
        self.episodes.headerItem().setToolTip(6, tr("Tamaño del mp3 según el RSS. Con «~», estimado por la duración"))
        self.episodes.headerItem().setToolTip(4, tr("Escuchas en iVoox (se actualizan al abrir y con «Buscar episodios nuevos»)"))
        self.episodes.headerItem().setToolTip(5, tr("«Me gusta» en iVoox"))
        self.episodes.setSortingEnabled(True)
        self.episodes.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        self.episodes.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.episodes.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, w in ((1, 90), (2, 80), (3, 190), (4, 80), (5, 75), (6, 80)):
            self.episodes.header().setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.episodes.setColumnWidth(col, w)
        self.episodes.header().setStretchLastSection(False)
        self.episodes.itemChanged.connect(lambda *_: self._update_estimate())
        self.episodes.itemDoubleClicked.connect(self._episode_double)
        self.episodes.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.episodes.customContextMenuRequested.connect(self._episode_menu)
        self.episodes.currentItemChanged.connect(lambda cur, _prev: self.show_details(cur))
        details = QWidget()
        dl_ = QVBoxLayout(details)
        dl_.setContentsMargins(0, 0, 0, 0)
        self.curve = LaughCurve()
        self.curve.setVisible(False)
        self.curve.seek.connect(lambda t: self._play_current(t))
        self.details = QTextBrowser()
        self.details.setOpenLinks(False)
        self.details.anchorClicked.connect(self._details_link)
        self.details.setPlaceholderText(tr("Selecciona un episodio para ver quién participa, el resumen y los "
                                           "momentos con más risas."))
        dl_.addWidget(self.curve)
        dl_.addWidget(self.details, 1)
        vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.addWidget(self.episodes)
        vsplit.addWidget(details)
        vsplit.setSizes([420, 260])
        el.addWidget(vsplit, 1)
        row = QHBoxLayout()
        latest = QPushButton(tr("Marcar los 5 más recientes"))
        latest.clicked.connect(lambda: self._check_latest(5))
        missing = QPushButton(tr("Marcar los que les falta resumen o risas"))
        missing.setToolTip(tr("Episodios ya indexados: se completan sin volver a transcribir. Para las risas "
                              "se vuelve a descargar el audio un momento."))
        missing.clicked.connect(self._check_missing)
        none = QPushButton(tr("Desmarcar todo"))
        none.clicked.connect(lambda: self._check_all(False))
        self.index_btn = QPushButton(tr("Indexar marcados"))
        self.index_btn.setProperty("kind", "primary")
        self.index_btn.clicked.connect(self.index_checked)
        self.stop_btn = QPushButton(tr("Detener"))
        self.stop_btn.setToolTip(tr("Quita los episodios de la cola y detiene el que se está procesando"))
        self.stop_btn.clicked.connect(self.stop_all)
        self.dl_btn = QPushButton(tr("Solo descargar el mp3"))
        self.dl_btn.setToolTip(tr("Descarga los mp3 de los episodios marcados en la carpeta de audio, sin transcribirlos. "
                                  "Si después los indexas, se aprovecha el mp3 descargado."))
        self.dl_btn.clicked.connect(lambda: self.download_episodes(self._checked()))
        folder = QPushButton(tr("Abrir la carpeta de transcripciones"))
        folder.setToolTip(tr("Cada episodio indexado se guarda también como TXT con su minuto"))
        folder.clicked.connect(self.open_transcripts_folder)
        row.addWidget(latest)
        row.addWidget(missing)
        row.addWidget(none)
        row.addWidget(folder)
        row.addStretch(1)
        row.addWidget(self.stop_btn)
        row.addWidget(self.dl_btn)
        row.addWidget(self.index_btn)
        el.addLayout(row)
        self.estimate = QLabel("")
        self.estimate.setObjectName("Muted")
        self.estimate.setWordWrap(True)
        el.addWidget(self.estimate)
        self.tabs.addTab(eps, tr("Episodios"))
        split.addWidget(self.tabs)
        split.setStretchFactor(1, 1)
        split.setSizes([260, 900])
        root.addWidget(split, 1)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        root.addWidget(self.status)
        self.player = AudioBar()
        root.addWidget(self.player)

    # ------------------------------------------------------------------
    def _selected_podcast(self) -> int | None:
        it = self.channels.currentItem()
        return it.data(ROLE_EP) if it else None

    def _reload_channels(self, select: int | None = None) -> None:
        current = select if select is not None else self._selected_podcast()
        self.channels.blockSignals(True)
        self.channels.clear()
        pods = self.lib.podcasts()
        all_item = QListWidgetItem(tr("Todos los canales"))
        all_item.setData(ROLE_EP, None)
        self.channels.addItem(all_item)
        chosen = all_item
        for p in pods:
            it = QListWidgetItem(f"{p.title}\n" + tr("{v} de {v2} episodios indexados", v=p.indexed, v2=p.episodes))
            it.setData(ROLE_EP, p.id)
            it.setToolTip(p.author or p.title)
            self.channels.addItem(it)
            if p.id == current:
                chosen = it
        self.channels.setCurrentItem(chosen)
        self.channels.blockSignals(False)
        self._update_stats()
        self._channel_selected()

    def _update_stats(self) -> None:
        s = self.lib.stats()
        self.stats.setText(tr("{v} episodios indexados de {v2} · {v3} de audio buscable", v=s["indexed"],
                              v2=s["episodes"], v3=hours_text(s["hours"])))
        self.counts_changed.emit()

    def counts(self) -> tuple[int, int]:
        pods = self.lib.podcasts()
        return len(pods), self.lib.stats()["active"]

    def _channel_selected(self) -> None:
        self._fill_episodes()
        if self.query.text().strip():
            self.run_search()

    def _fill_episodes(self) -> None:
        from mis.engines import laughs

        self._laughs_ok = laughs.available()
        pid = self._selected_podcast()
        self.episodes.blockSignals(True)
        self.episodes.setSortingEnabled(False)
        self.episodes.clear()
        self._items.clear()
        for ep in self.lib.episodes(pid):
            short = indexer.short_title(ep.title, ep.podcast_title)
            title = short if pid is not None else f"{ep.podcast_title} · {short}"
            size, exact = ep.size_estimate
            it = _EpisodeItem([title, date_text(ep.published), hms(ep.duration) if ep.duration else "", "",
                               count_text(ep.listens), count_text(ep.likes), size_text(size, exact)])
            it.setData(0, ROLE_EP, ep.id)
            for col, val in ((1, ep.published), (2, ep.duration), (4, ep.listens), (5, ep.likes), (6, size)):
                it.setData(col, ROLE_SORT, -1 if val is None else val)
            for col in (2, 4, 5, 6):
                it.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            it.setToolTip(0, ep.title)
            self._items[ep.id] = it
            self._style_episode(it, ep)
            self.episodes.addTopLevelItem(it)
        self.episodes.setSortingEnabled(True)
        self.episodes.blockSignals(False)
        self._update_estimate()

    def _missing(self, ep: EpisodeRow) -> list[str]:
        """Lo que se puede completar de un episodio ya indexado (sin repetir la transcripción)."""
        if ep.status != INDEXED:
            return []
        if ep.incomplete:
            return ["transcript", "laughs", "summary"]  # se rehace entera
        settings = self.settings_provider()
        out = []
        if settings.podcast_laughs and self._laughs_ok and not ep.has_laughs:
            out.append("laughs")
        if settings.podcast_summaries and not ep.has_summary:
            out.append("summary")
        return out

    def _style_episode(self, it: QTreeWidgetItem, ep: EpisodeRow) -> None:
        if ep.status in (NEW, ERROR) or self._missing(ep):
            flags = it.flags() | Qt.ItemFlag.ItemIsUserCheckable
            it.setFlags(flags)
            if it.data(0, Qt.ItemDataRole.CheckStateRole) is None:
                it.setCheckState(0, Qt.CheckState.Unchecked)
        else:
            it.setData(0, Qt.ItemDataRole.CheckStateRole, None)
        text = status_text(ep)
        if ep.id in self._progress and ep.active:
            frac, msg = self._progress[ep.id]
            text = msg or text
            if frac >= 0 and ep.status == TRANSCRIBING:
                text = tr("Transcribiendo {v} %", v=int(frac * 100))
            elif frac >= 0 and ep.status == DOWNLOADING:
                text = tr("Descargando {v} %", v=int(frac * 100))
            elif frac >= 0 and ep.status == SUMMARIZING:
                text = tr("Resumiendo {v} %", v=int(frac * 100))
        if ep.local_audio and not ep.active and Path(ep.local_audio).is_file():
            text = (text + " · mp3") if text else "mp3"
        elif ep.keep_audio and ep.status != INDEXED and not ep.active:
            text = (text + " · " if text else "") + tr("conservará el mp3")
        tip = ep.error or text
        if ep.incomplete:
            text = tr("Incompleta ({v} de {v2} min)", v=int(ep.transcript_end // 60), v2=int(ep.duration // 60))
            tip = tr("La transcripción se para antes de tiempo (el mp3 se descargó cortado). Márcala y pulsa "
                     "«Indexar marcados» para hacerla de nuevo.")
        elif ep.status == INDEXED and ep.summary_error and not ep.has_summary:
            text += " · " + tr("sin resumen")
            tip = tr("No se ha podido resumir: {v}", v=ep.summary_error)
        it.setText(3, text)
        it.setToolTip(3, tip)

    def _checked(self) -> list[EpisodeRow]:
        out = []
        for i in range(self.episodes.topLevelItemCount()):
            it = self.episodes.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.CheckStateRole) is not None and it.checkState(0) == Qt.CheckState.Checked:
                ep = self.lib.episode(it.data(0, ROLE_EP))
                if ep:
                    out.append(ep)
        return out

    def _check_missing(self) -> None:
        self.episodes.blockSignals(True)
        for i in range(self.episodes.topLevelItemCount()):
            it = self.episodes.topLevelItem(i)
            ep = self.lib.episode(it.data(0, ROLE_EP))
            if ep and it.data(0, Qt.ItemDataRole.CheckStateRole) is not None and self._missing(ep):
                it.setCheckState(0, Qt.CheckState.Checked)
        self.episodes.blockSignals(False)
        self._update_estimate()

    def _check_latest(self, n: int) -> None:
        self.episodes.blockSignals(True)
        done = 0
        items = [self.episodes.topLevelItem(i) for i in range(self.episodes.topLevelItemCount())]
        items.sort(key=lambda it: -(it.data(1, ROLE_SORT) or 0))  # los más recientes, aunque se ordene por escuchas
        for it in items:
            if it.data(0, Qt.ItemDataRole.CheckStateRole) is None or it.text(3).startswith(tr("Indexado")):
                continue
            if done < n:
                it.setCheckState(0, Qt.CheckState.Checked)
                done += 1
        self.episodes.blockSignals(False)
        self._update_estimate()

    def _check_all(self, on: bool) -> None:
        self.episodes.blockSignals(True)
        for i in range(self.episodes.topLevelItemCount()):
            it = self.episodes.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.CheckStateRole) is not None:
                it.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.episodes.blockSignals(False)
        self._update_estimate()

    def _update_estimate(self) -> None:
        eps = self._checked()
        model = self.settings_provider().podcast_model or "small"
        pending = len(self.queue.pending()) + (1 if self.queue.current else 0)
        tail = tr(" · En cola: {v}", v=pending) if pending else ""
        if not eps:
            self.estimate.setText(tr("Marca los episodios que quieras poder buscar.") + tail)
            self.index_btn.setEnabled(False)
            self.dl_btn.setEnabled(False)
        else:
            settings = self.settings_provider()
            hours = sum(e.duration for e in eps) / 3600
            cost = 0.0
            for e in eps:
                h = (e.duration or 3600) / 3600
                todo = self._missing(e) if e.status == INDEXED else ["transcript", "laughs", "summary"]
                if "transcript" in todo:
                    cost += h * SPEED.get(model, 1.0)
                if "laughs" in todo and settings.podcast_laughs and self._laughs_ok:
                    cost += h * LAUGH_SPEED
                if "summary" in todo and settings.podcast_summaries:
                    cost += h * SUMMARY_SPEED
            extras = [tr("risas")] if settings.podcast_laughs and self._laughs_ok else []
            extras += [tr("resumen")] if settings.podcast_summaries else []
            need_dl = [e for e in eps if e.status != INDEXED or "laughs" in self._missing(e)]
            total = sum(e.size_estimate[0] for e in need_dl)
            exact = all(e.size_estimate[1] for e in need_dl)
            dl_text = (" · " + tr("descarga {v}", v=size_text(total, exact))) if total else ""
            self.estimate.setText(tr("{v} episodio(s) · {v2} de audio · llevará unas {v3} en este ordenador "
                                     "(Whisper «{v4}»{v5}, orientativo).", v=len(eps), v2=hours_text(hours),
                                     v3=hours_text(cost), v4=model,
                                     v5=(" + " + " + ".join(extras)) if extras else "") + dl_text + tail)
            self.index_btn.setEnabled(True)
            self.dl_btn.setEnabled(self._dl_cancel is None)
        self.stop_btn.setEnabled(bool(pending) or self._dl_cancel is not None)

    # ------------------------------------------------------------------
    def _run(self, fn, done, with_progress: bool = False) -> None:
        call = _Call(fn, self, with_progress)
        call.progress.connect(self.status.setText)
        self._calls.append(call)

        def finish(result, error):
            self._calls.remove(call)
            if getattr(self, "_closed", False):
                call.deleteLater()
                return
            done(result, error)
            call.deleteLater()

        call.done.connect(finish)
        call.start()

    def add_channel(self) -> None:
        url = self.url.text().strip()
        if not url:
            self.url.setFocus()
            return
        self.status.setText(tr("Leyendo el canal…"))

        def done(result, error):
            if error is not None:
                self._show_error(error)
                return
            channel, archived = result
            pid, new = self.lib.upsert_channel(channel, url)
            if archived:
                self.lib.mark_archive_done(pid)
            self.url.clear()
            self.status.setText(tr("«{v}»: {v2} episodios con audio público.", v=channel.title, v2=len(channel.episodes)))
            self._reload_channels(select=pid)
            self.tabs.setCurrentIndex(1)

        self._run(lambda prog: feeds.load_channel_full(url, progress=prog, cancel=self._net_cancel), done,
                  with_progress=True)

    def refresh_channels(self, startup: bool = False) -> None:
        """Lee de nuevo los canales: episodios nuevos y cifras de iVoox (escuchas, «me gusta»)."""
        pods = self.lib.podcasts()
        if not pods or not self.refresh_btn.isEnabled() or getattr(self, "_closed", False):
            return
        self.refresh_btn.setEnabled(False)
        self.status.setText(tr("Buscando episodios nuevos…"))

        def work(prog):
            found, errors, per_channel, new_ids = 0, [], [], []
            for p in pods:
                try:
                    ch, archived = feeds.load_channel_full(p.feed_url, known=self.lib.guids(p.feed_url),
                                                           archive=not p.archive_done, progress=prog,
                                                           cancel=self._net_cancel)
                    pid, new = self.lib.upsert_channel(ch)
                    if archived:
                        self.lib.mark_archive_done(pid)
                    found += new
                    if new:
                        per_channel.append(f"{p.title}: {new}")
                        new_ids += list(self.lib.last_new_ids)
                except MISError as exc:
                    errors.append(f"{p.title}: {exc.message}")
            return found, errors, per_channel, new_ids

        def done(result, error):
            self.refresh_btn.setEnabled(True)
            if error is not None:
                self._show_error(error)
                return
            found, errors, per_channel, new_ids = result
            settings = self.settings_provider()
            if found:
                msg = tr("Episodios nuevos · {v}", v=" · ".join(per_channel))
                if settings.podcast_auto_index_new and new_ids:
                    eps = [e for e in (self.lib.episode(i) for i in new_ids) if e]
                    self.queue.enqueue([e.id for e in sorted(eps, key=lambda e: -e.published)])
                    msg += " " + tr("Puestos en cola para indexar.")
            else:
                msg = tr("No hay episodios nuevos.") + " " + tr("Escuchas y «me gusta» actualizados.")
            self.status.setText(msg + (" " + " · ".join(errors) if errors else ""))
            if startup and found:
                self.notify.emit(msg)
            self._reload_channels()

        self._run(work, done, with_progress=True)

    def index_checked(self) -> None:
        eps = self._checked()
        if not eps:
            return
        settings = self.settings_provider()
        model = settings.podcast_model or "small"
        if any(e.status != INDEXED for e in eps) and indexer.needs_model_download(settings):
            r = QMessageBox.question(
                self, tr("Descargar el modelo de Whisper"),
                tr("Para indexar podcasts se usa el modelo «{model}» de faster-whisper, que todavía no está en este "
                   "ordenador. Se descargará una vez desde {host} (unos {mb} MB). Solo se descarga el modelo: "
                   "el audio y las transcripciones no salen del ordenador.\n\nContinuar?",
                   model=model, host=fastwhisper.SOURCE_HOST, mb=fastwhisper.DOWNLOAD_MB.get(model, 500)))
            if r != QMessageBox.StandardButton.Yes:
                return
        for e in eps:
            if e.incomplete:  # se vuelve a hacer desde cero (descarga incluida)
                indexer.forget_transcript(self.lib, settings, e)
        ids = [e.id for e in sorted(eps, key=lambda e: -e.published)]
        added = self.queue.enqueue(ids)
        keep = tr("Los mp3 se borran tras indexar (se escuchan en línea).") if not settings.podcast_keep_audio else ""
        self.status.setText(tr("{v} episodio(s) en cola. Se descargan de iVoox y se transcriben en este ordenador.",
                               v=added) + (" " + keep if keep else ""))
        self._fill_episodes()

    def _channel_menu(self, pos) -> None:
        it = self.channels.itemAt(pos)
        pid = it.data(ROLE_EP) if it else None
        if pid is None:
            return
        pod = self.lib.podcast(pid)
        menu = QMenu(self)
        web = menu.addAction(tr("Abrir la página del canal"))
        web.setEnabled(bool(pod and pod.link))
        rm = menu.addAction(tr("Quitar el canal…"))
        act = menu.exec(self.channels.viewport().mapToGlobal(pos))
        if act is web and pod:
            QDesktopServices.openUrl(QUrl(pod.link))
        elif act is rm and pod:
            r = QMessageBox.question(self, tr("Quitar el canal"),
                                     tr("Se quitará «{v}» y su índice de búsqueda de la biblioteca. Las transcripciones "
                                        "guardadas se conservan y se reutilizan si vuelves a añadirlo.\n\nQuitar?",
                                        v=pod.title))
            if r == QMessageBox.StandardButton.Yes:
                self.queue.cancel([e.id for e in self.lib.episodes(pid)])
                self.lib.remove_podcast(pid)
                self._reload_channels()

    # ------------------------------------------------------------------
    def run_search(self) -> None:
        if getattr(self, "_closed", False):
            return
        text = self.query.text().strip()
        self.results.clear()
        if not text:
            self.result_info.setText("")
            return
        hits = self.lib.search(text, self._selected_podcast())
        groups: dict[int, QTreeWidgetItem] = {}
        for h in hits:
            top = groups.get(h.episode_id)
            if top is None:
                label = f"{h.podcast_title} · {indexer.short_title(h.episode_title, h.podcast_title)}"
                top = QTreeWidgetItem([label, date_text(h.published)])
                top.setToolTip(0, label)
                top.setData(0, ROLE_EP, h.episode_id)
                top.setData(0, ROLE_START, h.start)
                f = top.font(0)
                f.setBold(True)
                top.setFont(0, f)
                groups[h.episode_id] = top
                self.results.addTopLevelItem(top)
            when = tr("Resumen") if h.start < 0 else hms(h.start)
            child = QTreeWidgetItem([when, h.snippet.replace("[", "«").replace("]", "»")])
            child.setData(0, ROLE_EP, h.episode_id)
            child.setData(0, ROLE_START, h.start)
            child.setToolTip(1, child.text(1))
            top.addChild(child)
        for top in groups.values():
            n = top.childCount()
            top.setText(1, tr("{v} momento(s) · {v2}", v=n, v2=top.text(1)))
        if len(groups) <= 5:
            self.results.expandAll()
        self.result_info.setText(
            tr("{v} momento(s) en {v2} episodio(s). Doble clic para escuchar desde ese punto.", v=len(hits), v2=len(groups))
            if hits else tr("Sin resultados en los episodios indexados."))

    def _play_hit(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        eid = item.data(0, ROLE_EP)
        if float(item.data(0, ROLE_START) or 0) < 0:  # coincidencia en el resumen: mostrar la ficha
            self.tabs.setCurrentIndex(1)
            it = self._items.get(eid)
            if it is not None:
                self.episodes.setCurrentItem(it)
                self.episodes.scrollToItem(it)
            return
        ep = self.lib.episode(eid) if eid is not None else None
        if ep:
            self.player.open(ep, max(0.0, float(item.data(0, ROLE_START) or 0) - 3))

    def _episode_double(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        ep = self.lib.episode(item.data(0, ROLE_EP))
        if ep and ep.status == INDEXED:
            self.open_txt(ep)
        elif ep:
            self.player.open(ep, 0.0)

    def show_details(self, item: QTreeWidgetItem | None) -> None:
        ep = self.lib.episode(item.data(0, ROLE_EP)) if item is not None else None
        self._detail_ep = ep.id if ep else None
        if ep is None:
            self.details.clear()
            self.curve.set_data(None)
            return
        esc = __import__("html").escape
        summ = self.lib.summary(ep.id)
        laughs = self.lib.laughs(ep.id)
        self.curve.set_data(laughs)
        parts = [f"<h3>{esc(indexer.short_title(ep.title, ep.podcast_title))}</h3>"]
        if summ:
            people = ", ".join(esc(p["name"]) + (f" <i>({esc(p['role'])})</i>" if p.get("role") else "")
                               for p in summ.get("participants", []))
            if people:
                parts.append(f"<p><b>{esc(tr('Participantes'))}:</b> {people}</p>")
            if summ.get("mentioned"):
                parts.append(f"<p><b>{esc(tr('Se habla de'))}:</b> {esc(', '.join(summ['mentioned']))}</p>")
            if summ.get("short"):
                parts.append(f"<p>{esc(summ['short'])}</p>")
            if summ.get("long"):
                parts.append(f"<h4>{esc(tr('Resumen extenso'))}</h4>")
                parts += [f"<p>{esc(p)}</p>" for p in summ["long"].split("\n") if p.strip()]
            if summ.get("topics"):
                parts.append(f"<h4>{esc(tr('Temas'))}</h4><p>")
                parts += [f"<a href='play:{t['start']}'>{clock(t['start'])}</a> {esc(t['title'])}<br>"
                          for t in summ["topics"]]
                parts.append("</p>")
        elif ep.status == INDEXED:
            msg = (tr("No se ha podido resumir: {v}", v=ep.summary_error) if ep.summary_error
                   else tr("Todavía sin resumen. Márcalo y pulsa «Indexar marcados» para hacerlo."))
            parts.append(f"<p><i>{esc(msg)}</i></p>")
        else:
            parts.append(f"<p><i>{esc(tr('El resumen y las risas aparecerán cuando el episodio esté indexado.'))}</i></p>")
        if laughs and laughs.get("moments"):
            chunks = self.lib.transcript(ep.id)
            parts.append(f"<h4>{esc(tr('Momentos con más risas'))}</h4><p>")
            for m in sorted(laughs["moments"], key=lambda m: -m["score"]):
                ctx = next((t for a, b, t in chunks if a <= m["start"] <= b + 1), "")
                ctx = ctx if len(ctx) <= 200 else ctx[:200].rsplit(" ", 1)[0] + "…"
                parts.append(f"<a href='play:{max(0.0, m['start'] - 8)}'>{clock(m['start'])}</a> {esc(ctx)}<br>")
            parts.append("</p>")
        elif laughs is not None:
            parts.append(f"<p><i>{esc(tr('No se han detectado risas claras en este episodio.'))}</i></p>")
        self.details.setHtml("".join(parts))

    def _details_link(self, url: QUrl) -> None:
        text = url.toString()
        if text.startswith("play:"):
            self._play_current(float(text[5:]))

    def _play_current(self, seconds: float) -> None:
        ep = self.lib.episode(self._detail_ep) if self._detail_ep is not None else None
        if ep:
            self.player.open(ep, max(0.0, seconds))

    def _txt(self, ep: EpisodeRow) -> Path:
        pod = self.lib.podcast(ep.podcast_id)
        return indexer.txt_path(self.settings_provider(), pod.title if pod else ep.podcast_title, ep)

    def open_txt(self, ep: EpisodeRow) -> None:
        path = self._txt(ep)
        if not path.is_file():
            indexer.export_existing(self.lib, self.settings_provider())
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            self.status.setText(tr("No se encuentra la transcripción de este episodio."))

    def open_transcripts_folder(self) -> None:
        pid = self._selected_podcast()
        settings = self.settings_provider()
        folder = indexer.export_root(settings)
        pod = self.lib.podcast(pid) if pid is not None else None
        if pod:
            sub = indexer.txt_path(settings, pod.title, EpisodeRow(0, pid, "", "x", None, 0, 0, "", "", NEW, "", "",
                                                                    "", "")).parent
            folder = sub if sub.is_dir() else folder
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _episode_menu(self, pos) -> None:
        it = self.episodes.itemAt(pos)
        ep = self.lib.episode(it.data(0, ROLE_EP)) if it else None
        if ep is None:
            return
        menu = QMenu(self)
        txt = menu.addAction(tr("Abrir la transcripción (TXT)"))
        txt.setEnabled(ep.status == INDEXED)
        redo = menu.addAction(tr("Volver a transcribir…"))
        redo.setEnabled(ep.status in (INDEXED, ERROR) and not ep.active)
        play = menu.addAction(tr("Escuchar el episodio"))
        web = menu.addAction(tr("Abrir la página del episodio"))
        web.setEnabled(bool(ep.link))
        menu.addSeparator()
        sel = [e for e in (self.lib.episode(i.data(0, ROLE_EP)) for i in self.episodes.selectedItems()) if e]
        if ep.id not in {e.id for e in sel}:
            sel = [ep]
        to_get = [e for e in sel if not indexer.has_local_audio(e) and not e.active]
        get_size = sum(e.size_estimate[0] for e in to_get)
        get_text = (tr("Descargar el mp3 sin transcribir ({v})", v=size_text(get_size, all(e.size_estimate[1] for e in to_get)))
                    if len(to_get) <= 1 else
                    tr("Descargar {v} mp3 sin transcribir ({v2})", v=len(to_get),
                       v2=size_text(get_size, all(e.size_estimate[1] for e in to_get))))
        get = menu.addAction(get_text if get_size else tr("Descargar el mp3 sin transcribir"))
        get.setEnabled(bool(to_get) and self._dl_cancel is None)
        has_mp3 = bool(ep.local_audio and Path(ep.local_audio).is_file())
        size, exact = ep.size_estimate
        keep = menu.addAction(tr("Conservar el mp3 ({v})", v=size_text(size, exact)) if size else tr("Conservar el mp3"))
        keep.setCheckable(True)
        keep.setChecked(ep.keep_audio or has_mp3)
        keep.setEnabled(not ep.active)
        keep.setToolTip(tr("Se guarda junto a las transcripciones, en la carpeta «Audio» del podcast"))
        show_mp3 = menu.addAction(tr("Mostrar el mp3 en la carpeta"))
        show_mp3.setEnabled(has_mp3)
        del_mp3 = menu.addAction(tr("Borrar el mp3 para liberar espacio"))
        del_mp3.setEnabled(has_mp3 and not ep.active)
        menu.addSeparator()
        folder = menu.addAction(tr("Abrir la carpeta de transcripciones"))
        act = menu.exec(self.episodes.viewport().mapToGlobal(pos))
        if act is get:
            self.download_episodes(to_get, ask=len(to_get) > 1)
        elif act is redo:
            self.retranscribe(ep)
        elif act is keep:
            self.set_keep_audio(ep, keep.isChecked())
        elif act is show_mp3:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(ep.local_audio).parent)))
        elif act is del_mp3:
            self.delete_mp3(ep)
        elif act is txt:
            self.open_txt(ep)
        elif act is play:
            self.player.open(ep, 0.0)
        elif act is web:
            QDesktopServices.openUrl(QUrl(ep.link))
        elif act is folder:
            self.open_transcripts_folder()

    def set_keep_audio(self, ep: EpisodeRow, keep: bool) -> None:
        """Marcar para conservar el mp3. Si el episodio ya está indexado, se descarga ahora."""
        self.lib.set_keep_audio(ep.id, keep)
        if not keep or ep.status != INDEXED or (ep.local_audio and Path(ep.local_audio).is_file()):
            if keep:
                self.status.setText(tr("Se conservará el mp3 de «{v}» al indexarlo.", v=ep.title[:80]))
            self._refresh_item(ep.id)
            return
        self.status.setText(tr("Descargando el mp3 de «{v}»…", v=ep.title[:80]))

        def done(path, error):
            if error is not None:
                self.lib.set_keep_audio(ep.id, False)
                self._show_error(error)
            else:
                self.status.setText(tr("mp3 guardado en {v}", v=str(path)))
            self._refresh_item(ep.id)

        self._run(lambda prog: indexer.download_audio(
            self.lib, self.settings_provider(), self.lib.episode(ep.id), cancel=self._net_cancel,
            progress=lambda f, m: prog(tr("Descargando el mp3: {v} %", v=int((f or 0) * 100)))), done,
            with_progress=True)

    def stop_all(self) -> None:
        self.queue.cancel(None)
        if self._dl_cancel is not None:
            self._dl_cancel.cancel()

    def download_episodes(self, eps: list[EpisodeRow], ask: bool = True) -> None:
        """Solo descargar: los mp3 a la carpeta de audio, uno detrás de otro, sin transcribir."""
        eps = [e for e in eps if not indexer.has_local_audio(e) and not e.active]
        if not eps:
            self.status.setText(tr("Los episodios marcados ya tienen el mp3 descargado."))
            return
        if self._dl_cancel is not None:
            return
        settings = self.settings_provider()
        size = sum(e.size_estimate[0] for e in eps)
        exact = all(e.size_estimate[1] for e in eps)
        folder = indexer.audio_root(settings, eps[0].podcast_title).parent
        if ask:
            r = QMessageBox.question(
                self, tr("Solo descargar el mp3"),
                tr("Se descargarán {v} mp3 ({v2}) de la web del podcast a:\n{v3}\n\nNo se transcriben. Continuar?",
                   v=len(eps), v2=size_text(size, exact) if size else tr("tamaño desconocido"), v3=str(folder)))
            if r != QMessageBox.StandardButton.Yes:
                return
        from mis.core.cancel import CancelToken
        from mis.core.errors import CancelledError

        token = CancelToken()
        self._dl_cancel = token
        self._update_estimate()
        ids = [e.id for e in sorted(eps, key=lambda e: -e.published)]

        def work(prog):
            got, errors = 0, []
            for k, eid in enumerate(ids, 1):
                if token.cancelled or self._net_cancel.cancelled:
                    break
                e = self.lib.episode(eid)
                if e is None or indexer.has_local_audio(e):
                    continue
                label = e.title[:70]
                prog(tr("Descargando {v} de {v2}: «{v3}»", v=k, v2=len(ids), v3=label))
                try:
                    indexer.download_audio(
                        self.lib, settings, e, cancel=token,
                        progress=lambda f, m, k=k, label=label: prog(
                            tr("Descargando {v} de {v2}: «{v3}» · {v4} %", v=k, v2=len(ids), v3=label,
                               v4=int((f or 0) * 100))))
                    got += 1
                except CancelledError:
                    break
                except MISError as exc:
                    errors.append(f"{label}: {exc.message}")
            return got, errors

        def done(result, error):
            self._dl_cancel = None
            if error is not None:
                self._show_error(error)
            else:
                got, errors = result
                msg = tr("{v} mp3 descargado(s) en {v2}", v=got, v2=str(folder))
                if token.cancelled:
                    msg = tr("Descarga detenida.") + " " + msg
                if errors:
                    msg += " · " + tr("Con errores: {v}", v=" · ".join(errors[:3]))
                    log.warning("Descarga de mp3: %s", errors)
                self.status.setText(msg)
            self._fill_episodes()
            self._update_estimate()

        self._run(work, done, with_progress=True)

    def retranscribe(self, ep: EpisodeRow, ask: bool = True) -> None:
        """Rehacer un episodio desde cero: descarga, Whisper, risas y resumen."""
        if ask:
            h = (ep.duration or 3600) / 3600
            model = self.settings_provider().podcast_model or "small"
            r = QMessageBox.question(
                self, tr("Volver a transcribir"),
                tr("Se borrarán la transcripción, el resumen y las risas de «{v}» y se hará todo de nuevo "
                   "(unas {v2} en este ordenador).\n\nContinuar?", v=ep.title[:80],
                   v2=hours_text(h * (SPEED.get(model, 1.0) + SUMMARY_SPEED + LAUGH_SPEED))))
            if r != QMessageBox.StandardButton.Yes:
                return
        indexer.forget_transcript(self.lib, self.settings_provider(), ep)
        self.queue.enqueue([ep.id])
        self.status.setText(tr("«{v}» en cola para transcribirlo de nuevo.", v=ep.title[:80]))
        self._refresh_item(ep.id)
        self._update_stats()

    def delete_mp3(self, ep: EpisodeRow) -> None:
        path = Path(ep.local_audio)
        r = QMessageBox.question(self, tr("Borrar el mp3"),
                                 tr("Se borrará {v}. La transcripción, el resumen y las risas se conservan, y "
                                    "el episodio se podrá seguir escuchando en línea.\n\nBorrar?", v=path.name))
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            self.status.setText(tr("No se ha podido borrar: {v}", v=str(exc)))
            return
        self.lib.set_keep_audio(ep.id, False)
        self.lib.set_status(ep.id, ep.status, ep.error, local_audio="")
        self._refresh_item(ep.id)

    def _refresh_item(self, eid: int) -> None:
        it, ep = self._items.get(eid), self.lib.episode(eid)
        if it is not None and ep is not None:
            self.episodes.blockSignals(True)
            self._style_episode(it, ep)
            self.episodes.blockSignals(False)

    # ------------------------------------------------------------------
    def _on_progress(self, eid: int, frac: float, msg: str) -> None:
        if getattr(self, "_closed", False):
            return
        self._progress[eid] = (frac, msg)
        it = self._items.get(eid)
        ep = self.lib.episode(eid) if it is not None else None
        if it is not None and ep:
            self._style_episode(it, ep)
        if ep and msg:
            pct = f" · {int(frac * 100)} %" if frac >= 0 else ""
            self.status.setText(f"{ep.title[:70]} · {msg}{pct}")

    def _on_changed(self, eid: int) -> None:
        if getattr(self, "_closed", False):
            return
        ep = self.lib.episode(eid)
        if ep and not ep.active:
            self._progress.pop(eid, None)
            if ep.status == ERROR:
                self.status.setText(f"{ep.title[:70]} · {ep.error}")
            elif ep.status == INDEXED:
                self.status.setText(tr("Indexado: {v}. Transcripción en {path}", v=ep.title[:80], path=str(self._txt(ep))))
        it = self._items.get(eid)
        if it is not None and ep:
            self.episodes.blockSignals(True)
            self._style_episode(it, ep)
            self.episodes.blockSignals(False)
        self._update_estimate()
        if ep and ep.id == self._detail_ep and not ep.active:
            self.show_details(self._items.get(ep.id))
        if ep and ep.status == INDEXED:
            self._update_stats()
            if self.query.text().strip():
                self.run_search()

    def _refresh_all(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._reload_channels()

    def _show_error(self, error: Exception) -> None:
        if isinstance(error, MISError):
            self.status.setText(error.message + (" " + error.hint if error.hint else ""))
            log.warning("Podcasts: %s %s", error.message, error.detail)
        else:
            self.status.setText(tr("Error inesperado: {v}", v=type(error).__name__))
            log.error("Podcasts: %r", error)

    def busy(self) -> bool:
        return self.queue.busy() or self._dl_cancel is not None

    def shutdown(self) -> None:
        self._search_timer.stop()
        self._closed = True
        self._net_cancel.cancel()
        if self._dl_cancel is not None:
            self._dl_cancel.cancel()
        for sig in (self.queue.progress, self.queue.changed, self.queue.idle):
            try:  # las señales pendientes del hilo ya no deben tocar la biblioteca cerrada
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        self.player.stop()
        self.queue.shutdown()
        for call in list(self._calls):
            call.wait(5000)
        self.lib.close()


__all__ = ["PodcastsPage", "AudioBar"]
