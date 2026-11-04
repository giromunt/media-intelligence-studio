"""Componentes visuales reutilizables."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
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
    "acquire": "Fuente",
    "audio": "Audio",
    "transcribe": "Transcripción",
    "translate": "Traducción",
    "export": "Subtítulos",
    "video": "Vídeo",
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
            for st in STAGE_ORDER:
                rec = job.stage(st)
                self.states.append((st.value, rec.state, rec.message))
        tips = [f"{STAGE_LABELS[STAGE_ORDER[i]]}: {m or s}" for i, (_k, s, m) in enumerate(self.states)]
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
        self.caption = "Sin actividad"
        self.setMinimumHeight(118)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def clear(self, caption: str = "Sin actividad") -> None:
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


class JobRow(QWidget):
    """Fila de la lista de trabajos."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 9, 14, 9)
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

    def _elide(self) -> None:
        fm = QFontMetrics(self.title.font())
        self.title.setText(fm.elidedText(self._full_title, Qt.TextElideMode.ElideRight, max(60, self.width() - 30)))

    def update_from(self, job: Job, status_text: str, detail: str, fraction: float | None) -> None:
        self._full_title = job.title
        self._elide()
        self.setToolTip(job.title)
        self.pill.set_status(job.status, status_text)
        self.sub.setText(detail)
        running = job.status == JobStatus.RUNNING.value
        self.bar.setVisible(running)
        if running:
            if fraction is None or fraction < 0:
                self.bar.setRange(0, 0)
            else:
                self.bar.setRange(0, 1000)
                self.bar.setValue(int(fraction * 1000))
