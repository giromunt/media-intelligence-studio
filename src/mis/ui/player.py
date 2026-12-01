"""Reproductor integrado con subtítulo superpuesto.

Se usa QGraphicsView + QGraphicsVideoItem en lugar de QVideoWidget porque en
Windows QVideoWidget es una ventana nativa y no admite superponer widgets
encima. Así el subtítulo se dibuja sobre el vídeo con el mismo estilo que tendrá
al incrustarse (ver ``ui/caption.py``).
"""

from __future__ import annotations
from mis.i18n import tr

import bisect
from pathlib import Path

from PySide6.QtCore import QRectF, QSizeF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QStyleOptionSlider,
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from mis.core.config import Settings
from mis.subtitles.formats import format_clock
from mis.ui.caption import paint_caption
from mis.ui.theme import C, mono_font

try:  # QtMultimedia puede faltar en instalaciones mínimas de Qt
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QGraphicsVideoItem

    HAS_MULTIMEDIA = True
except Exception:  # pragma: no cover
    HAS_MULTIMEDIA = False


class Cues:
    """Índice ordenado de subtítulos para buscar el activo en O(log n)."""

    def __init__(self, items: list[tuple[float, float, str]] | None = None) -> None:
        self.items = sorted(items or [], key=lambda c: c[0])
        self.starts = [c[0] for c in self.items]

    def index_at(self, t: float) -> int:
        i = bisect.bisect_right(self.starts, t) - 1
        if 0 <= i < len(self.items) and self.items[i][0] <= t < self.items[i][1]:
            return i
        return -1

    def text_at(self, t: float) -> str:
        i = self.index_at(t)
        return self.items[i][2] if i >= 0 else ""


class _Overlay(QGraphicsItem):
    def __init__(self, player: "Player") -> None:
        super().__init__()
        self.player = player
        self.rect = QRectF()
        self.setZValue(10)

    def boundingRect(self) -> QRectF:
        return self.rect

    def paint(self, p: QPainter, _opt, _w=None) -> None:
        text = self.player.current_text()
        if text and self.player.settings is not None:
            paint_caption(p, self.rect, text, self.player.settings)


class TrimSlider(QSlider):
    """Barra de tiempo que muestra en amarillo el tramo marcado para recortar."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.range_ms: tuple[int, int] | None = None

    def set_range_ms(self, rng: tuple[int, int] | None) -> None:
        self.range_ms = rng
        self.update()

    def paintEvent(self, e) -> None:
        if self.range_ms and self.maximum() > 0:
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            groove = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                                 QStyle.SubControl.SC_SliderGroove, self)
            span = max(1, self.maximum() - self.minimum())
            x0 = groove.left() + groove.width() * (self.range_ms[0] - self.minimum()) / span
            x1 = groove.left() + groove.width() * (self.range_ms[1] - self.minimum()) / span
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            band = QRectF(x0, groove.center().y() - 5, max(2.0, x1 - x0), 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C["signal"]))
            p.drawRoundedRect(band, 4, 4)
            p.end()
        super().paintEvent(e)


class _View(QGraphicsView):
    resized = Signal()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.resized.emit()


class Player(QWidget):
    position_changed = Signal(float)  # segundos
    duration_changed = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.settings: Settings | None = None
        self.cues = Cues()
        self.override_text: str | None = None
        self._duration = 0.0
        self._position = 0.0
        self._seeking = False
        self._want_first_frame = False
        self._video_size = QSizeF(16, 9)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.scene = QGraphicsScene(self)
        self.scene.setBackgroundBrush(QColor(C["frame"]))
        self.view = _View(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.view.setStyleSheet(f"background:{C['frame']}; border-radius: 8px;")
        self.view.setMinimumSize(220, 124)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.view.resized.connect(self._layout)
        lay.addWidget(self.view, 1)

        self.message = QLabel("", self.view)
        self.message.setStyleSheet("color:#8C96A3; background: transparent;")
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.play_btn = QPushButton()
        self.play_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.play_btn.setToolTip(tr("Reproducir / pausa (Ctrl+Espacio)"))
        self.play_btn.setFixedWidth(42)
        self.play_btn.clicked.connect(self.toggle)
        self.back_btn = QPushButton("−5 s")
        self.back_btn.clicked.connect(lambda: self.seek(self._position - 5))
        self.fwd_btn = QPushButton("+5 s")
        self.fwd_btn.clicked.connect(lambda: self.seek(self._position + 5))
        self.slider = TrimSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider.sliderReleased.connect(self._slider_released)
        self.slider.sliderMoved.connect(lambda v: self._set_time_label(v / 1000))
        self.time = QLabel("0:00 / 0:00")
        self.time.setFont(mono_font(9))
        self.time.setObjectName("Muted")
        controls.addWidget(self.play_btn)
        controls.addWidget(self.back_btn)
        controls.addWidget(self.fwd_btn)
        controls.addWidget(self.slider, 1)
        controls.addWidget(self.time)
        lay.addLayout(controls)

        self.media = None
        self.video_item = None
        if HAS_MULTIMEDIA:
            self.media = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.media.setAudioOutput(self.audio)
            self.video_item = QGraphicsVideoItem()
            self.video_item.nativeSizeChanged.connect(self._native_size)
            self.scene.addItem(self.video_item)
            self.media.setVideoOutput(self.video_item)
            self.media.positionChanged.connect(self._on_position)
            self.media.durationChanged.connect(self._on_duration)
            self.media.playbackStateChanged.connect(self._on_state)
            self.media.errorOccurred.connect(self._on_error)
            self.media.mediaStatusChanged.connect(self._on_status)
        self.overlay = _Overlay(self)
        self.scene.addItem(self.overlay)
        self.set_enabled(False, tr("Sin vídeo"))

    # ------------------------------------------------------------------
    def set_settings(self, settings: Settings) -> None:
        self.settings = settings
        self.overlay.update()

    def set_enabled(self, enabled: bool, message: str = "") -> None:
        for w in (self.play_btn, self.back_btn, self.fwd_btn, self.slider):
            w.setEnabled(enabled)
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self._layout()

    def load(self, path: Path | None) -> None:
        self.stop()
        self._duration = self._position = 0.0
        self.slider.setRange(0, 0)
        self._set_time_label(0)
        from mis.core import reach

        found = reach.exists(path) if path is not None else False
        if not found:
            if path is None:
                msg = tr("Este trabajo no tiene vídeo que reproducir")
            elif found is None:
                msg = tr("El archivo está en una unidad de red que no responde ({v})", v = reach.root_of(path))
            else:
                msg = tr("No se encuentra el archivo de vídeo")
            self.set_enabled(False, msg)
            if self.media:
                self.media.setSource(QUrl())
            return
        if not self.media:
            self.set_enabled(False, tr("El reproductor no está disponible en esta instalación de Qt"))
            return
        self._want_first_frame = True
        self.media.setSource(QUrl.fromLocalFile(str(path)))
        self.set_enabled(True, "")

    def set_cues(self, items: list[tuple[float, float, str]]) -> None:
        self.cues = Cues(items)
        self.overlay.update()

    def current_text(self) -> str:
        if self.override_text is not None:
            return self.override_text
        return self.cues.text_at(self._position)

    def set_trim_range(self, start: float | None, end: float | None) -> None:
        """Tramo a resaltar, en segundos del archivo que se reproduce (None = sin recorte)."""
        if start is None and end is None:
            self.slider.set_range_ms(None)
            return
        s = int((start or 0.0) * 1000)
        e = int((end if end is not None else self._duration) * 1000)
        self.slider.set_range_ms((s, max(s, e)))

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def position(self) -> float:
        return self._position

    def seek(self, seconds: float) -> None:
        seconds = max(0.0, min(seconds, self._duration or seconds))
        self._position = seconds
        if self.media:
            self.media.setPosition(int(seconds * 1000))
        self._set_time_label(seconds)
        if not self.slider.isSliderDown():
            self.slider.setValue(int(seconds * 1000))
        self.overlay.update()

    def toggle(self) -> None:
        if not self.media or not self.play_btn.isEnabled():
            return
        if self.media.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.media.pause()
        else:
            self.media.play()

    def stop(self) -> None:
        self._want_first_frame = False
        if self.media:
            self.media.stop()

    def release(self) -> None:
        """Suelta el archivo de vídeo (en Windows, abierto impide mover o borrar la carpeta)."""
        self.stop()
        if self.media:
            self.media.setSource(QUrl())
        self.set_enabled(False, "")

    # ------------------------------------------------------------------
    def _slider_released(self) -> None:
        self._seeking = False
        self.seek(self.slider.value() / 1000)

    def _on_position(self, ms: int) -> None:
        self._position = ms / 1000
        if not self._seeking:
            self.slider.setValue(ms)
            self._set_time_label(self._position)
        self.overlay.update()
        self.position_changed.emit(self._position)

    def _on_duration(self, ms: int) -> None:
        self._duration = ms / 1000
        self.slider.setRange(0, ms)
        self.duration_changed.emit(self._duration)
        self._set_time_label(self._position)

    def _on_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        icon = QStyle.StandardPixmap.SP_MediaPause if playing else QStyle.StandardPixmap.SP_MediaPlay
        self.play_btn.setIcon(self.style().standardIcon(icon))

    def _on_status(self, status) -> None:
        # Mostrar el primer fotograma de un archivo recién cargado, sin reproducir.
        # Solo una vez por carga y fuera de esta señal: llamar a pause() dentro de
        # mediaStatusChanged (p. ej. mientras se ejecuta stop()) puede bloquear Qt.
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._want_first_frame:
            self._want_first_frame = False
            QTimer.singleShot(0, self._show_first_frame)

    def _show_first_frame(self) -> None:
        if self.media and self.media.playbackState() == QMediaPlayer.PlaybackState.StoppedState \
                and self.media.mediaStatus() == QMediaPlayer.MediaStatus.LoadedMedia:
            self.media.pause()

    def _on_error(self, _err, text: str) -> None:
        self.set_enabled(False, tr("No se puede reproducir: {text}", text = text))

    def _native_size(self, size) -> None:
        if size.width() > 0 and size.height() > 0:
            self._video_size = QSizeF(size)
        self._layout()

    def _set_time_label(self, t: float) -> None:
        self.time.setText(f"{format_clock(t)} / {format_clock(self._duration)}")

    def _layout(self) -> None:
        vw, vh = self.view.viewport().width(), self.view.viewport().height()
        self.scene.setSceneRect(0, 0, vw, vh)
        ar = self._video_size.width() / max(1.0, self._video_size.height())
        w, h = vw, vw / ar
        if h > vh:
            h, w = vh, vh * ar
        frame = QRectF((vw - w) / 2, (vh - h) / 2, w, h)
        if self.video_item is not None:
            self.video_item.setPos(frame.topLeft())
            self.video_item.setSize(frame.size())
        self.overlay.prepareGeometryChange()
        self.overlay.rect = frame
        self.overlay.update()
        self.message.setGeometry(0, 0, vw, vh)
