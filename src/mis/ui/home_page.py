"""Pantalla de inicio: elegir entre el módulo de vídeos y el de libros."""

from __future__ import annotations
from mis.i18n import tr

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPen, QLinearGradient, QPainter, QPainterPath, QPixmap, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from mis.ui.theme import C

MODULES = {
    "media": (tr("Vídeos y audio"),
              tr("Descarga de YouTube o X, transcribe, traduce, subtitula y resume vídeos, audios y subtítulos."),
              tr("Abrir vídeos")),
    "books": (tr("Libros EPUB"),
              tr("Traduce libros completos a otro idioma conservando capítulos, índice, estilos e imágenes."),
              tr("Abrir libros")),
    "podcasts": (tr("Podcasts"),
                 tr("Indexa canales de iVoox y busca en qué podcast y en qué minuto se habló de un tema."),
                 tr("Abrir podcasts")),
}


def module_pixmap(module: str, size: int = 72) -> QPixmap:
    """Icono dibujado (sin archivos): pantalla con «play» o libro abierto, con los colores del logo."""
    scale = 2
    pm = QPixmap(size * scale, size * scale)
    pm.setDevicePixelRatio(scale)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0, QColor("#3B6FE0"))
    grad.setColorAt(1, QColor(C["tile"]))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
    s = size
    if module == "media":
        p.setBrush(QColor("white"))
        p.drawPolygon(QPolygonF([QPointF(s * 0.40, s * 0.27), QPointF(s * 0.40, s * 0.59), QPointF(s * 0.66, s * 0.43)]))
        p.setBrush(QColor(C["signal"]))  # línea de subtítulo
        p.drawRoundedRect(QRectF(s * 0.24, s * 0.70, s * 0.52, s * 0.07), s * 0.035, s * 0.035)
    elif module == "podcasts":
        p.setBrush(QColor("white"))  # micrófono
        p.drawRoundedRect(QRectF(s * 0.40, s * 0.20, s * 0.20, s * 0.36), s * 0.10, s * 0.10)
        pen_w = s * 0.05
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("white"), pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(QRectF(s * 0.31, s * 0.26, s * 0.38, s * 0.38), 180 * 16, 180 * 16)
        p.drawLine(QPointF(s * 0.50, s * 0.64), QPointF(s * 0.50, s * 0.73))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C["signal"]))
        p.drawRoundedRect(QRectF(s * 0.32, s * 0.74, s * 0.36, s * 0.06), s * 0.03, s * 0.03)
    else:
        p.setBrush(QColor("white"))
        for x0, x1 in ((0.20, 0.485), (0.515, 0.80)):
            page = QPainterPath()
            page.addRoundedRect(QRectF(s * x0, s * 0.27, s * (x1 - x0), s * 0.46), s * 0.03, s * 0.03)
            p.drawPath(page)
        p.setBrush(QColor(C["signal"]))
        p.drawRoundedRect(QRectF(s * 0.56, s * 0.36, s * 0.19, s * 0.05), s * 0.02, s * 0.02)
        p.setBrush(QColor("#AEB4E6"))
        for y in (0.36, 0.46, 0.56):
            p.drawRoundedRect(QRectF(s * 0.245, s * y, s * 0.19, s * 0.05), s * 0.02, s * 0.02)
        for y in (0.46, 0.56):
            p.drawRoundedRect(QRectF(s * 0.56, s * y, s * 0.19, s * 0.05), s * 0.02, s * 0.02)
    p.end()
    return pm


class ModuleCard(QPushButton):
    """Tarjeta grande y pulsable (también con Intro o Espacio)."""

    def __init__(self, module: str, parent=None) -> None:
        super().__init__(parent)
        title, text, action = MODULES[module]
        self.module = module
        self.setObjectName("ModuleCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setMinimumSize(250, 250)
        self.setMaximumWidth(340)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 26, 26, 22)
        lay.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(module_pixmap(module))
        icon.setFixedSize(72, 72)
        lay.addWidget(icon)
        lay.addSpacing(8)
        t = QLabel(title)
        t.setObjectName("CardTitle")
        lay.addWidget(t)
        d = QLabel(text)
        d.setObjectName("Muted")
        d.setWordWrap(True)
        lay.addWidget(d)
        lay.addStretch(1)
        self.info = QLabel("")
        self.info.setObjectName("CardInfo")
        lay.addWidget(self.info)
        go = QLabel(action + "  →")
        go.setObjectName("CardAction")
        lay.addWidget(go)
        for w in (icon, t, d, self.info, go):  # el clic lo recibe la tarjeta
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


class HomePage(QFrame):
    chosen = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("HomePage")
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 24)
        root.addStretch(2)
        title = QLabel(tr("¿Con qué quieres trabajar?"))
        title.setObjectName("HomeTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(title)
        sub = QLabel(tr("Todo se procesa en este ordenador. Puedes cambiar de módulo cuando quieras desde la barra superior."))
        sub.setObjectName("Muted")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        root.addWidget(sub)
        root.addSpacing(22)
        row = QHBoxLayout()
        row.setSpacing(22)
        row.addStretch(1)
        self.cards: dict[str, ModuleCard] = {}
        for module in MODULES:
            card = ModuleCard(module)
            card.clicked.connect(lambda _=False, m=module: self.chosen.emit(m))
            self.cards[module] = card
            row.addWidget(card, 1)
        row.addStretch(1)
        root.addLayout(row)
        root.addStretch(3)

    def set_counts(self, counts: dict[str, tuple[int, int]]) -> None:
        """``{módulo: (trabajos, en marcha)}`` para la línea informativa de cada tarjeta."""
        nouns = {"media": (tr("trabajo"), tr("trabajos")), "books": (tr("libro"), tr("libros")),
                 "podcasts": (tr("canal"), tr("canales"))}
        for module, card in self.cards.items():
            total, running = counts.get(module, (0, 0))
            one, many = nouns[module]
            text = tr("Aún no hay ninguno") if not total else f"{total} {one if total == 1 else many}"
            if running:
                text += (tr(" · {running} episodios en cola", running = running) if module == "podcasts"
                         else tr(" · {running} en marcha", running = running))
            card.info.setText(text)


__all__ = ["HomePage", "ModuleCard", "MODULES", "module_pixmap"]
