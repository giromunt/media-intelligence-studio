"""Componentes visuales reutilizables."""

from __future__ import annotations
from mis.i18n import tr

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QSizePolicy, QVBoxLayout, QWidget

from mis.jobs.model import STAGE_LABELS, STAGE_ORDER, Job, JobStatus, StageState
from mis.subtitles.formats import format_clock
from mis.ui.theme import C

STATE_STYLE = {
    StageState.PENDING.value: (C["line"], C["faint"]),
    StageState.RUNNING.value: (C["signal"], C["ink"]),
    StageState.DONE.value: (C["ok"], C["ink"]),
    StageState.SKIPPED.value: (C["bg"], C["faint"]),
    StageState.ERROR.value: (C["error"], C["error"]),
    StageState.CANCELLED.value: (C["faint"], C["muted"]),
}

SHORT_STAGE = {
    "acquire": tr("Fuente"),
    "clip": tr("Recorte"),
    "audio": tr("Audio"),
    "transcribe": tr("Transcripción"),
    "translate": tr("Traducción"),
    "export": tr("Subtítulos"),
    "speakers": tr("Hablantes"),
    "captures": tr("Capturas"),
    "analysis": tr("Análisis"),
    "documents": tr("Documentos"),
    "video": tr("Vídeo"),
}


class StageStrip(QWidget):
    """Secuencia de etapas del trabajo (es un proceso ordenado, de ahí la línea)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.states: list[tuple[str, str, str]] = []
        self.setMinimumHeight(54)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def set_job(self, job: Job | None) -> None:
        self.states = []
        if job:
            for st in job.visible_stages():  # solo las etapas que este trabajo usa
                rec = job.stage(st)
                self.states.append((st.value, rec.state, rec.message))
        from mis.jobs.model import Stage as _Stage

        tips = [f"{STAGE_LABELS[_Stage(k)]}: {m or s}" for (k, s, m) in self.states]
        self.setToolTip("\n".join(tips))
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(600, 54)

    def paintEvent(self, _e) -> None:
        if not self.states:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self.states)
        w = self.width()
        margin = 40
        step = (w - 2 * margin) / max(1, n - 1)
        y = 16
        if n == 1:
            step = 0
        # línea base
        p.setPen(QPen(QColor(C["line"]), 2))
        p.drawLine(int(margin), y, int(w - margin), y)
        font = QFont(self.font())
        font.setPointSizeF(font.pointSizeF() * 0.92)
        p.setFont(font)
        fm = QFontMetrics(font)
        for i, (key, state, _msg) in enumerate(self.states):
            x = margin + i * step
            fill, text_color = STATE_STYLE.get(state, STATE_STYLE["pending"])
            # tramo completado
            if i > 0 and state in ("done", "running", "skipped") and self.states[i - 1][1] in ("done", "skipped"):
                p.setPen(QPen(QColor(C["ok"]), 2))
                p.drawLine(int(x - step), y, int(x), y)
            r = 7 if state != "running" else 9
            p.setPen(QPen(QColor(fill if state != "skipped" else C["line"]), 2))
            p.setBrush(QColor(fill) if state not in ("pending", "skipped") else QColor(C["surface"]))
            p.drawEllipse(QRectF(x - r, y - r, 2 * r, 2 * r))
            if state == "done":
                p.setPen(QPen(QColor("white"), 2))
                p.drawLine(int(x - 3), y, int(x - 1), y + 3)
                p.drawLine(int(x - 1), y + 3, int(x + 4), y - 3)
            elif state == "error":
                p.setPen(QPen(QColor("white"), 2))
                p.drawLine(int(x - 3), y - 3, int(x + 3), y + 3)
                p.drawLine(int(x - 3), y + 3, int(x + 3), y - 3)
            label = SHORT_STAGE.get(key, key)
            p.setPen(QColor(text_color))
            f2 = QFont(font)
            f2.setBold(state == "running")
            f2.setStrikeOut(state == "skipped")
            p.setFont(f2)
            tw = QFontMetrics(f2).horizontalAdvance(label)
            p.drawText(int(x - tw / 2), y + 18 + fm.ascent(), label)
            p.setFont(font)
        p.end()


class LivePreview(QWidget):
    """Lo que Whisper está escuchando ahora, mostrado como un subtítulo real."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.lines: list[tuple[float, str]] = []
        self.caption = tr("Sin actividad")
        self.setMinimumHeight(92)
        self.setMaximumHeight(130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def clear(self, caption: str = tr("Sin actividad")) -> None:
        self.lines = []
        self.caption = caption
        self.update()

    def push(self, start: float, text: str) -> None:
        self.lines.append((start, text))
        self.lines = self.lines[-2:]
        self.update()

    def set_caption(self, caption: str) -> None:
        self.caption = caption
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C["frame"]))
        p.drawRoundedRect(rect, 8, 8)
        small = QFont(self.font())
        small.setPointSizeF(small.pointSizeF() * 0.9)
        p.setFont(small)
        p.setPen(QColor("#8C96A3"))
        p.drawText(rect.adjusted(14, 10, -14, -10), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, self.caption)
        if not self.lines:
            p.end()
            return
        big = QFont(self.font())
        big.setPointSizeF(big.pointSizeF() * 1.25)
        big.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(big)
        y = rect.bottom() - 14
        for idx, (start, text) in enumerate(reversed(self.lines)):
            current = idx == 0
            elided = fm.elidedText(text, Qt.TextElideMode.ElideLeft, int(rect.width() - 120))
            p.setFont(big)
            p.setPen(QColor(C["signal"] if current else "#C9CED6"))
            tw = fm.horizontalAdvance(elided)
            p.drawText(int(rect.center().x() - tw / 2), int(y - fm.descent()), elided)
            p.setFont(small)
            p.setPen(QColor("#6F7986"))
            p.drawText(int(rect.left() + 14), int(y - fm.descent()), format_clock(start))
            y -= fm.height() + 4
        p.end()


STATUS_COLORS = {
    JobStatus.PENDING.value: (C["bg"], C["muted"]),
    JobStatus.QUEUED.value: (C["primary_soft"], C["primary"]),
    JobStatus.RUNNING.value: (C["signal_soft"], "#6B5200"),
    JobStatus.COMPLETED.value: (C["ok_soft"], C["ok"]),
    JobStatus.ERROR.value: (C["error_soft"], C["error"]),
    JobStatus.CANCELLED.value: (C["bg"], C["muted"]),
    JobStatus.INTERRUPTED.value: (C["signal_soft"], "#6B5200"),
}


class StatusPill(QLabel):
    def set_status(self, status: str, text: str) -> None:
        bg, fg = STATUS_COLORS.get(status, (C["bg"], C["muted"]))
        self.setText(text)
        self.setStyleSheet(
            f"background:{bg}; color:{fg}; border-radius:9px; padding:2px 9px; font-weight:600; font-size:9pt;"
        )


_THUMB_CACHE: dict[tuple, QPixmap] = {}


def job_thumbnail(job: Job, w: int, h: int, radius: float = 8) -> QPixmap:
    """Miniatura redondeada del trabajo o, si no hay imagen, un marcador del tipo de fuente."""
    thumb = job.work_dir / "thumb.jpg" if job.dir else None
    stamp = thumb.stat().st_mtime_ns if thumb and thumb.exists() else 0
    key = (job.id, stamp, w, h, job.source_kind, bool(job.source_info.get("has_video")))
    if key in _THUMB_CACHE:
        return _THUMB_CACHE[key]
    ratio = 2
    pm = QPixmap(w * ratio, h * ratio)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    rect = QRectF(0, 0, w, h)
    clip = QPainterPath()
    clip.addRoundedRect(rect, radius, radius)
    p.setClipPath(clip)
    src = QPixmap(str(thumb)) if stamp else QPixmap()
    if not src.isNull():
        scaled = src.scaled(int(w * ratio), int(h * ratio), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        sx = (scaled.width() / ratio - w) / 2
        sy = (scaled.height() / ratio - h) / 2
        p.drawPixmap(QPointF(-sx, -sy), scaled)
    else:
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor("#2F5FD0"))
        g.setColorAt(1, QColor(C["tile"]))
        p.fillRect(rect, g)
        p.setPen(Qt.PenStyle.NoPen)
        cx, cy = w / 2, h / 2
        unit = min(w, h) / 6
        if job.source_kind == "subtitles":
            p.setBrush(QColor(C["signal"]))
            p.drawRoundedRect(QRectF(cx - 2.2 * unit, cy - 0.8 * unit, 4.4 * unit, 0.8 * unit), 0.4 * unit, 0.4 * unit)
            p.setBrush(QColor(255, 255, 255, 110))
            p.drawRoundedRect(QRectF(cx - 1.4 * unit, cy + 0.4 * unit, 2.8 * unit, 0.7 * unit), 0.35 * unit, 0.35 * unit)
        elif job.source_info and not job.source_info.get("has_video"):
            p.setBrush(QColor(255, 255, 255, 220))
            heights = [0.8, 1.8, 2.8, 1.6, 2.4, 1.0, 1.9]
            bw = 0.42 * unit
            x0 = cx - (len(heights) * bw * 1.6) / 2
            for i, hh in enumerate(heights):
                p.drawRoundedRect(QRectF(x0 + i * bw * 1.6, cy - hh * unit / 2, bw, hh * unit), bw / 2, bw / 2)
        else:
            p.setBrush(QColor(255, 255, 255, 230))
            tri = QPolygonF([QPointF(cx - unit, cy - 1.3 * unit), QPointF(cx - unit, cy + 1.3 * unit),
                             QPointF(cx + 1.4 * unit, cy)])
            p.drawPolygon(tri)
    p.setClipping(False)
    p.setPen(QPen(QColor(0, 0, 0, 30), 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    p.end()
    if len(_THUMB_CACHE) > 300:
        _THUMB_CACHE.clear()
    _THUMB_CACHE[key] = pm
    return pm


class JobRow(QWidget):
    """Fila de la lista de trabajos: miniatura, título, estado y progreso."""

    THUMB_W, THUMB_H = 76, 43

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(11)
        self.thumb = QLabel()
        self.thumb.setFixedSize(self.THUMB_W, self.THUMB_H)
        outer.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignTop)
        col = QWidget()
        outer.addWidget(col, 1)
        lay = QVBoxLayout(col)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.title = QLabel()
        self.title.setStyleSheet("font-weight:600;")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.pill = StatusPill()
        self.sub = QLabel()
        self.sub.setObjectName("Muted")
        self.sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self.pill)
        top.addWidget(self.sub, 1)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setFixedHeight(4)
        lay.addWidget(self.title)
        lay.addLayout(top)
        lay.addWidget(self.bar)
        self._full_title = ""

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._elide()
        self._elide_detail()

    def _elide_detail(self) -> None:
        text = getattr(self, "_full_detail", "")
        fm = QFontMetrics(self.sub.font())
        avail = max(40, self.width() - self.THUMB_W - 40 - self.pill.sizeHint().width() - 12)
        self.sub.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, avail))
        self.sub.setToolTip(text if fm.horizontalAdvance(text) > avail else "")

    def _elide(self) -> None:
        fm = QFontMetrics(self.title.font())
        self.title.setText(fm.elidedText(self._full_title, Qt.TextElideMode.ElideRight,
                                         max(60, self.width() - self.THUMB_W - 40)))

    def update_from(self, job: Job, status_text: str, detail: str, fraction: float | None) -> None:
        self.thumb.setPixmap(job_thumbnail(job, self.THUMB_W, self.THUMB_H, 6))
        self._full_title = job.title
        self._elide()
        self.setToolTip(job.title)
        self.pill.set_status(job.status, status_text)
        self._full_detail = detail
        self._elide_detail()
        running = job.status == JobStatus.RUNNING.value
        self.bar.setVisible(running)
        if running:
            if fraction is None or fraction < 0:
                self.bar.setRange(0, 0)
            else:
                self.bar.setRange(0, 1000)
                self.bar.setValue(int(fraction * 1000))
