"""Dibujo de subtítulos con el mismo estilo que la incrustación (burn-in).

libass escala los SRT con una resolución de referencia de 288 píxeles de alto
(PlayResY). Aplicando la misma escala, el reproductor y la vista previa de
Ajustes muestran el subtítulo con el tamaño, márgenes y contorno que tendrá en
el vídeo incrustado.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen

from mis.core.config import Settings

ASS_PLAY_RES_Y = 288.0


def paint_caption(p: QPainter, frame: QRectF, text: str, s: Settings) -> None:
    if not text.strip():
        return
    scale = frame.height() / ASS_PLAY_RES_Y
    font = QFont(s.burn_font)
    font.setPixelSize(max(6, int(round(s.burn_font_size * scale))))
    font.setWeight(QFont.Weight.Bold)  # libass usa negrita por defecto en SRT
    fm = QFontMetricsF(font)
    lines = text.split("\n")
    line_h = fm.height()
    margin_v = s.burn_margin_v * scale
    outline = max(0.0, s.burn_outline * scale)
    fill = QColor(s.burn_primary_color)
    border = QColor(s.burn_outline_color)
    if s.burn_position == "top":  # Alignment=8 de libass: la primera línea pegada al margen superior
        bottom = frame.top() + margin_v + len(lines) * line_h
    else:
        bottom = frame.bottom() - margin_v
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    for i, line in enumerate(reversed(lines)):
        w = fm.horizontalAdvance(line)
        x = frame.center().x() - w / 2
        baseline = bottom - i * line_h - fm.descent()
        if s.burn_box_background:
            box = QColor(border)
            box.setAlpha(0xFF - 0x60)
            pad = max(2.0, 1.0 * scale)
            p.fillRect(QRectF(x - pad, baseline - fm.ascent() - pad, w + 2 * pad, line_h + 2 * pad), box)
            p.setPen(fill)
            p.setFont(font)
            p.drawText(QPointF(x, baseline), line)
            continue
        path = QPainterPath()
        path.addText(QPointF(x, baseline), font, line)
        if outline > 0:
            pen = QPen(border, outline * 2)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.strokePath(path, pen)
        p.fillPath(path, fill)
    p.restore()
