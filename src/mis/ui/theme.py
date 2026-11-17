"""Identidad visual.

Base gris fría, barra índigo y acciones en índigo (el degradado turquesa→azul→violeta del logo), con un único acento propio del oficio: el
amarillo de subtítulo (#FFD84D, el del logo), reservado para lo que está ocurriendo ahora
(etapa activa, progreso, vista previa en directo). Verde y rojo solo para estado.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).with_name("assets")


def app_icon() -> QIcon:
    icon = QIcon()
    for name in ("app.ico", "logo-256.png", "logo-64.png"):
        f = ASSETS / name
        if f.exists():
            icon.addFile(str(f))
    return icon


def logo_pixmap(size: int) -> QPixmap:
    """Logo nítido a cualquier tamaño (renderizado desde el SVG)."""
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    ratio = 2.0
    img = QImage(int(size * ratio), int(size * ratio), QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    r = QSvgRenderer(str(ASSETS / "logo.svg"))
    if r.isValid():
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r.render(p)
        p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(ratio)
    return pm

C = {
    "bg": "#E9ECF0",  # fondo de la ventana
    "panel": "#F6F7F9",  # paneles laterales
    "surface": "#FFFFFF",  # tarjetas y tablas
    "line": "#D5DAE1",
    "ink": "#1B2330",  # texto principal
    "muted": "#5E6876",
    "faint": "#8A93A0",
    "primary": "#3346B8",  # acciones principales (índigo del logo)
    "primary_hover": "#283A9C",
    "primary_soft": "#E2E6FA",
    "signal": "#FFD84D",  # amarillo de subtítulo (también en el logo): actividad en curso
    "signal_soft": "#FFF4C7",
    "ok": "#2E7350",
    "ok_soft": "#DDEFE4",
    "error": "#A8322D",
    "error_soft": "#F6DEDC",
    "frame": "#15191F",  # fondo de la vista previa tipo pantalla
    "tile": "#1B1F4B",  # índigo profundo (barra superior), a juego con el degradado del logo
}

UI_FONTS = ["Segoe UI Variable Text", "Segoe UI", "Inter", "Noto Sans", "DejaVu Sans"]
MONO_FONTS = ["Cascadia Mono", "Consolas", "JetBrains Mono", "DejaVu Sans Mono"]


def _pick(candidates: list[str]) -> str:
    families = set(QFontDatabase.families())
    for name in candidates:
        if name in families:
            return name
    return candidates[-1]


def mono_font(size: int = 9) -> QFont:
    f = QFont(_pick(MONO_FONTS), size)
    f.setStyleHint(QFont.StyleHint.Monospace)
    return f


def qss() -> str:
    c = C
    return f"""
QWidget {{ color: {c['ink']}; font-size: 10pt; }}
QMainWindow, QDialog {{ background: {c['bg']}; }}
QToolTip {{ background: {c['ink']}; color: white; border: none; padding: 6px 8px; }}

#TopBar {{ background: {c['tile']}; border-bottom: 1px solid #12153A; }}
#TopBar QLabel#AppTitle {{ color: white; font-size: 12pt; font-weight: 600; }}
#TopBar QLabel#AppSub {{ color: #AEB4E6; font-size: 9pt; }}
#TopBar QLineEdit#UrlBar {{
    background: rgba(255,255,255,0.10); color: white; border: 1px solid rgba(255,255,255,0.18);
    border-radius: 18px; padding: 7px 16px; selection-background-color: {c['signal']}; selection-color: {c['ink']};
}}
#TopBar QLineEdit#UrlBar:focus {{ background: rgba(255,255,255,0.16); border: 1px solid {c['signal']}; }}
#TopBar QPushButton {{
    background: transparent; color: #DCE6F0; border: 1px solid rgba(255,255,255,0.22); border-radius: 17px; padding: 6px 14px;
}}
#TopBar QPushButton:hover {{ background: rgba(255,255,255,0.08); border-color: rgba(255,255,255,0.4); }}
#TopBar QPushButton[kind="primary"] {{ background: {c['signal']}; color: {c['ink']}; border: none; font-weight: 700; }}
#TopBar QPushButton[kind="primary"]:hover {{ background: #FFE27A; }}
#Sidebar {{ background: {c['panel']}; border-right: 1px solid {c['line']}; }}
#SidebarTitle {{ color: {c['muted']}; font-weight: 600; padding: 12px 14px 4px 14px; }}
#DetailHeader {{ background: {c['surface']}; border-bottom: 1px solid {c['line']}; }}
#JobTitle {{ font-size: 15pt; font-weight: 600; }}
#Poster {{ border-radius: 10px; }}
#Muted {{ color: {c['muted']}; }}
#Faint {{ color: {c['faint']}; }}
#SectionTitle {{ font-size: 11pt; font-weight: 600; }}
#EmptyTitle {{ font-size: 14pt; font-weight: 600; }}
#HomePage {{ background: {c['bg']}; }}
#HomeTitle {{ font-size: 18pt; font-weight: 600; color: {c['ink']}; }}
QPushButton#ModuleCard {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 14px; text-align: left; padding: 0; min-height: 290px; min-width: 250px; }}
QPushButton#ModuleCard:hover {{ border: 2px solid {c['primary']}; background: #FBFCFF; }}
QPushButton#ModuleCard:focus {{ border: 2px solid {c['primary']}; }}
#CardTitle {{ font-size: 14pt; font-weight: 600; color: {c['ink']}; }}
#CardInfo {{ color: {c['faint']}; }}
#CardAction {{ color: {c['primary']}; font-weight: 600; }}
#TopBar QPushButton[kind="tab"] {{ border: none; border-radius: 6px; color: #C9CEF2; padding: 6px 12px; }}
#TopBar QPushButton[kind="tab"]:hover {{ background: rgba(255,255,255,0.10); color: white; }}
#TopBar QPushButton[kind="tab"]:checked {{ background: rgba(255,255,255,0.18); color: white; font-weight: 600; }}
#TopBar QPushButton[kind="logo"] {{ border: none; background: transparent; padding: 0; }}

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 6px;
    padding: 5px 8px; selection-background-color: {c['primary_soft']}; selection-color: {c['ink']};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QComboBox:focus {{
    border: 1px solid {c['primary']};
}}
#UrlBar {{ font-size: 10.5pt; padding: 7px 10px; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 0; border: none; }}

QPushButton {{
    background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 6px;
    padding: 6px 14px; min-height: 18px;
}}
QPushButton:hover {{ border-color: {c['faint']}; }}
QPushButton:pressed {{ background: {c['bg']}; }}
QPushButton:disabled {{ color: {c['faint']}; background: {c['panel']}; }}
QPushButton:focus {{ outline: none; border: 2px solid {c['primary']}; padding: 5px 13px; }}
QPushButton[kind="primary"] {{ background: {c['primary']}; color: white; border: 1px solid {c['primary']}; font-weight: 600; }}
QPushButton[kind="primary"]:hover {{ background: {c['primary_hover']}; }}
QPushButton[kind="primary"]:disabled {{ background: {c['faint']}; border-color: {c['faint']}; }}
QPushButton[kind="danger"] {{ color: {c['error']}; }}
QPushButton[kind="flat"] {{ border: none; background: transparent; color: {c['primary']}; padding: 6px 8px; }}
QPushButton[kind="flat"]:hover {{ text-decoration: underline; }}

QListView#JobList {{ background: transparent; border: none; outline: none; }}

QTabWidget::pane {{ border: none; background: {c['bg']}; }}
QTabBar::tab {{
    background: transparent; border: none; padding: 9px 16px; color: {c['muted']};
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: {c['ink']}; border-bottom: 2px solid {c['primary']}; font-weight: 600; }}
QTabBar::tab:hover {{ color: {c['ink']}; }}

QTableView, QTreeWidget, QListWidget {{
    background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 6px;
    gridline-color: {c['line']}; selection-background-color: {c['primary_soft']}; selection-color: {c['ink']};
    alternate-background-color: #FAFBFC;
}}
QHeaderView::section {{
    background: {c['panel']}; border: none; border-bottom: 1px solid {c['line']};
    padding: 6px 8px; color: {c['muted']}; font-weight: 600;
}}

QProgressBar {{ background: {c['line']}; border: none; border-radius: 3px; height: 6px; max-height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {c['signal']}; border-radius: 3px; }}

QGroupBox {{ border: 1px solid {c['line']}; border-radius: 8px; margin-top: 14px; padding: 12px 10px 10px 10px; background: {c['surface']}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {c['ink']}; font-weight: 600; }}
QCheckBox, QRadioButton {{ spacing: 7px; }}
QStatusBar {{ background: {c['surface']}; border-top: 1px solid {c['line']}; color: {c['muted']}; }}
QSplitter::handle {{ background: {c['line']}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c['line']}; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    font = QFont(_pick(UI_FONTS), 10)
    app.setFont(font)
    pal = app.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(C["bg"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(C["surface"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(C["ink"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(C["ink"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(C["primary_soft"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(C["ink"]))
    app.setPalette(pal)
    app.setStyleSheet(qss())
