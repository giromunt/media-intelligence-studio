"""Utilidades de maquetación para que la interfaz se adapte a cualquier pantalla.

- ``FlowLayout``: fila de controles que pasa a la línea siguiente cuando no cabe,
  en lugar de imponer un ancho mínimo a toda la ventana.
- ``fit_to_screen``: tamaño inicial de ventanas y diálogos acotado a la pantalla
  disponible (portátiles con escalado del 125–150 % dejan unos 1280×680 píxeles).
- ``scrollable``: envuelve un contenido largo en un área con desplazamiento.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QLayout, QScrollArea, QSizePolicy, QStyle, QWidget


class FlowLayout(QLayout):
    """Disposición en flujo (adaptación del ejemplo oficial de Qt)."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, hspacing: int = 6, vspacing: int = 6) -> None:
        super().__init__(parent)
        self._items = []
        self._h = hspacing
        self._v = vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:  # pragma: no cover - limpieza de Qt
        while self.count():
            self.takeAt(0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        # Todo en una sola línea si hay sitio.
        w = sum(i.sizeHint().width() for i in self._visible()) + self._h * max(0, len(self._visible()) - 1)
        h = max((i.sizeHint().height() for i in self._visible()), default=0)
        m = self.contentsMargins()
        return QSize(w + m.left() + m.right(), h + m.top() + m.bottom())

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._visible():
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _visible(self):
        return [i for i in self._items if not (i.widget() and i.widget().isHidden())]

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        for item in self._visible():
            hint = item.sizeHint()
            nxt = x + hint.width() + self._h
            if nxt - self._h > eff.right() + 1 and line_h > 0:
                x = eff.x()
                y += line_h + self._v
                nxt = x + hint.width() + self._h
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = nxt
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


def flow_row(*widgets: QWidget, hspacing: int = 6) -> QWidget:
    """Contenedor con los widgets dados en una fila que se reparte en varias si hace falta."""
    box = QWidget()
    lay = FlowLayout(box, 0, hspacing, 6)
    for w in widgets:
        lay.addWidget(w)
    sp = box.sizePolicy()
    sp.setHeightForWidth(True)
    sp.setHorizontalPolicy(QSizePolicy.Policy.Preferred)
    box.setSizePolicy(sp)
    return box


def available_geometry(widget: QWidget | None = None) -> QRect:
    screen = None
    if widget is not None:
        screen = widget.screen()
        parent = widget.parentWidget()
        if parent is not None and parent.isVisible():
            screen = parent.screen() or screen
    screen = screen or QGuiApplication.primaryScreen()
    return screen.availableGeometry()


def fit_to_screen(widget: QWidget, width: int, height: int, fraction: float = 0.92) -> None:
    """Redimensiona sin salirse de la pantalla y centra respecto al padre o la pantalla."""
    avail = available_geometry(widget)
    w = min(width, int(avail.width() * fraction))
    h = min(height, int(avail.height() * fraction))
    widget.resize(max(w, 200), max(h, 150))
    parent = widget.parentWidget()
    center = parent.frameGeometry().center() if parent is not None and parent.isVisible() else avail.center()
    geo = widget.frameGeometry()
    geo.moveCenter(center)
    # Mantener dentro de la pantalla disponible
    geo.moveLeft(max(avail.left(), min(geo.left(), avail.right() - geo.width())))
    geo.moveTop(max(avail.top(), min(geo.top(), avail.bottom() - geo.height())))
    widget.move(geo.topLeft())


def cap_to_screen(widget: QWidget, fraction: float = 0.95) -> None:
    """Impide que un diálogo crezca por encima del espacio disponible."""
    avail = available_geometry(widget)
    widget.setMaximumSize(int(avail.width() * fraction), int(avail.height() * fraction))


def scrollable(content: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidget(content)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.viewport().setAutoFillBackground(False)
    content.setAutoFillBackground(False)
    return area


def scrollbar_width(widget: QWidget) -> int:
    return widget.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
