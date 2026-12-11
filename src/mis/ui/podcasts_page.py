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
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QSlider,
                               QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from mis.core.errors import MISError
from mis.engines import fastwhisper
from mis.i18n import tr
from mis.podcasts import feeds, indexer
from mis.podcasts.library import (DOWNLOADING, ERROR, INDEXED, NEW, QUEUED, TRANSCRIBING, EpisodeRow,
                                  Library)
from mis.podcasts.queue import PodcastQueue

log = logging.getLogger(__name__)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    HAS_AUDIO = True
except ImportError:  # pragma: no cover
    HAS_AUDIO = False

# Tiempo de transcripción por hora de audio en una CPU normal (orientativo, int8).
SPEED = {"tiny": 0.1, "base": 0.2, "small": 0.45, "medium": 1.35, "large-v3": 3.0, "turbo": 1.2}
ROLE_EP = Qt.ItemDataRole.UserRole
ROLE_START = Qt.ItemDataRole.UserRole + 1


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
    return {NEW: "", QUEUED: tr("En cola"), DOWNLOADING: tr("Descargando"), TRANSCRIBING: tr("Transcribiendo"),
            INDEXED: tr("Indexado"), ERROR: tr("Error")}.get(ep.status, ep.status)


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
        url = QUrl.fromLocalFile(ep.local_audio) if local else QUrl(ep.audio_url)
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
        self._items: dict[int, QTreeWidgetItem] = {}
        self._build()
        self._reload_channels()
        self._run(lambda: indexer.export_existing(self.lib, settings_provider()), lambda *_: None)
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
        self.episodes.setHeaderLabels([tr("Episodio"), tr("Fecha"), tr("Duración"), tr("Estado")])
        self.episodes.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.episodes.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, w in ((1, 90), (2, 80), (3, 190)):
            self.episodes.header().setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.episodes.setColumnWidth(col, w)
        self.episodes.header().setStretchLastSection(False)
        self.episodes.itemChanged.connect(lambda *_: self._update_estimate())
        self.episodes.itemDoubleClicked.connect(self._episode_double)
        self.episodes.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.episodes.customContextMenuRequested.connect(self._episode_menu)
        el.addWidget(self.episodes, 1)
        row = QHBoxLayout()
        latest = QPushButton(tr("Marcar los 5 más recientes"))
        latest.clicked.connect(lambda: self._check_latest(5))
        none = QPushButton(tr("Desmarcar todo"))
        none.clicked.connect(lambda: self._check_all(False))
        self.index_btn = QPushButton(tr("Indexar marcados"))
        self.index_btn.setProperty("kind", "primary")
        self.index_btn.clicked.connect(self.index_checked)
        self.stop_btn = QPushButton(tr("Detener"))
        self.stop_btn.setToolTip(tr("Quita los episodios de la cola y detiene el que se está procesando"))
        self.stop_btn.clicked.connect(lambda: self.queue.cancel(None))
        folder = QPushButton(tr("Abrir la carpeta de transcripciones"))
        folder.setToolTip(tr("Cada episodio indexado se guarda también como TXT con su minuto"))
        folder.clicked.connect(self.open_transcripts_folder)
        row.addWidget(latest)
        row.addWidget(none)
        row.addWidget(folder)
        row.addStretch(1)
        row.addWidget(self.stop_btn)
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
        pid = self._selected_podcast()
        self.episodes.blockSignals(True)
        self.episodes.clear()
        self._items.clear()
        for ep in self.lib.episodes(pid):
            short = indexer.short_title(ep.title, ep.podcast_title)
            title = short if pid is not None else f"{ep.podcast_title} · {short}"
            it = QTreeWidgetItem([title, date_text(ep.published), hms(ep.duration) if ep.duration else "", ""])
            it.setData(0, ROLE_EP, ep.id)
            it.setToolTip(0, ep.title)
            self._items[ep.id] = it
            self._style_episode(it, ep)
            self.episodes.addTopLevelItem(it)
        self.episodes.blockSignals(False)
        self._update_estimate()

    def _style_episode(self, it: QTreeWidgetItem, ep: EpisodeRow) -> None:
        if ep.status in (NEW, ERROR):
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
        it.setText(3, text)
        it.setToolTip(3, ep.error or text)

    def _checked(self) -> list[EpisodeRow]:
        out = []
        for i in range(self.episodes.topLevelItemCount()):
            it = self.episodes.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.CheckStateRole) is not None and it.checkState(0) == Qt.CheckState.Checked:
                ep = self.lib.episode(it.data(0, ROLE_EP))
                if ep:
                    out.append(ep)
        return out

    def _check_latest(self, n: int) -> None:
        self.episodes.blockSignals(True)
        done = 0
        for i in range(self.episodes.topLevelItemCount()):
            it = self.episodes.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.CheckStateRole) is None:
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
        else:
            hours = sum(e.duration for e in eps) / 3600
            self.estimate.setText(tr("{v} episodio(s) · {v2} de audio · transcribirlos llevará unas {v3} en este "
                                     "ordenador con el modelo «{v4}» (orientativo).", v=len(eps), v2=hours_text(hours),
                                     v3=hours_text(hours * SPEED.get(model, 1.0)), v4=model) + tail)
            self.index_btn.setEnabled(True)
        self.stop_btn.setEnabled(bool(pending))

    # ------------------------------------------------------------------
    def _run(self, fn, done, with_progress: bool = False) -> None:
        call = _Call(fn, self, with_progress)
        call.progress.connect(self.status.setText)
        self._calls.append(call)

        def finish(result, error):
            self._calls.remove(call)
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

    def refresh_channels(self) -> None:
        pods = self.lib.podcasts()
        if not pods:
            return
        self.refresh_btn.setEnabled(False)
        self.status.setText(tr("Buscando episodios nuevos…"))

        def work(prog):
            found, errors = 0, []
            for p in pods:
                try:
                    ch, archived = feeds.load_channel_full(p.feed_url, known=self.lib.guids(p.feed_url),
                                                           archive=not p.archive_done, progress=prog,
                                                           cancel=self._net_cancel)
                    pid, new = self.lib.upsert_channel(ch)
                    if archived:
                        self.lib.mark_archive_done(pid)
                    found += new
                except MISError as exc:
                    errors.append(f"{p.title}: {exc.message}")
            return found, errors

        def done(result, error):
            self.refresh_btn.setEnabled(True)
            if error is not None:
                self._show_error(error)
                return
            found, errors = result
            msg = tr("{v} episodio(s) nuevo(s).", v=found) if found else tr("No hay episodios nuevos.")
            self.status.setText(msg + (" " + " · ".join(errors) if errors else ""))
            self._reload_channels()

        self._run(work, done, with_progress=True)

    def index_checked(self) -> None:
        eps = self._checked()
        if not eps:
            return
        settings = self.settings_provider()
        model = settings.podcast_model or "small"
        if indexer.needs_model_download(settings):
            r = QMessageBox.question(
                self, tr("Descargar el modelo de Whisper"),
                tr("Para indexar podcasts se usa el modelo «{model}» de faster-whisper, que todavía no está en este "
                   "ordenador. Se descargará una vez desde {host} (unos {mb} MB). Solo se descarga el modelo: "
                   "el audio y las transcripciones no salen del ordenador.\n\nContinuar?",
                   model=model, host=fastwhisper.SOURCE_HOST, mb=fastwhisper.DOWNLOAD_MB.get(model, 500)))
            if r != QMessageBox.StandardButton.Yes:
                return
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
            child = QTreeWidgetItem([hms(h.start), h.snippet.replace("[", "«").replace("]", "»")])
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
        ep = self.lib.episode(eid) if eid is not None else None
        if ep:
            self.player.open(ep, max(0.0, float(item.data(0, ROLE_START) or 0) - 3))

    def _episode_double(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        ep = self.lib.episode(item.data(0, ROLE_EP))
        if ep and ep.status == INDEXED:
            self.open_txt(ep)
        elif ep:
            self.player.open(ep, 0.0)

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
        play = menu.addAction(tr("Escuchar el episodio"))
        web = menu.addAction(tr("Abrir la página del episodio"))
        web.setEnabled(bool(ep.link))
        menu.addSeparator()
        folder = menu.addAction(tr("Abrir la carpeta de transcripciones"))
        act = menu.exec(self.episodes.viewport().mapToGlobal(pos))
        if act is txt:
            self.open_txt(ep)
        elif act is play:
            self.player.open(ep, 0.0)
        elif act is web:
            QDesktopServices.openUrl(QUrl(ep.link))
        elif act is folder:
            self.open_transcripts_folder()

    # ------------------------------------------------------------------
    def _on_progress(self, eid: int, frac: float, msg: str) -> None:
        self._progress[eid] = (frac, msg)
        it = self._items.get(eid)
        ep = self.lib.episode(eid) if it is not None else None
        if it is not None and ep:
            self._style_episode(it, ep)
        if ep and msg:
            pct = f" · {int(frac * 100)} %" if frac >= 0 else ""
            self.status.setText(f"{ep.title[:70]} · {msg}{pct}")

    def _on_changed(self, eid: int) -> None:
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
        if ep and ep.status == INDEXED:
            self._update_stats()
            if self.query.text().strip():
                self.run_search()

    def _refresh_all(self) -> None:
        self._reload_channels()

    def _show_error(self, error: Exception) -> None:
        if isinstance(error, MISError):
            self.status.setText(error.message + (" " + error.hint if error.hint else ""))
            log.warning("Podcasts: %s %s", error.message, error.detail)
        else:
            self.status.setText(tr("Error inesperado: {v}", v=type(error).__name__))
            log.error("Podcasts: %r", error)

    def busy(self) -> bool:
        return self.queue.busy()

    def shutdown(self) -> None:
        self._search_timer.stop()
        self._closed = True
        self._net_cancel.cancel()
        self.player.stop()
        self.queue.shutdown()
        for call in list(self._calls):
            call.wait(5000)
        self.lib.close()


__all__ = ["PodcastsPage", "AudioBar"]
