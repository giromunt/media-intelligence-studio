"""Genera los iconos PNG/ICO a partir de src/mis/ui/assets/logo.svg.

Uso: python scripts/build_icons.py   (requiere PySide6)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

ASSETS = Path(__file__).resolve().parents[1] / "src" / "mis" / "ui" / "assets"


def render(renderer: QSvgRenderer, size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(p)
    p.end()
    return img


def main() -> int:
    QGuiApplication(sys.argv)
    r = QSvgRenderer(str(ASSETS / "logo.svg"))
    if not r.isValid():
        print("logo.svg no válido")
        return 1
    render(r, 256).save(str(ASSETS / "logo-256.png"))
    render(r, 64).save(str(ASSETS / "logo-64.png"))
    # ICO multirresolución para Windows (barra de tareas, accesos directos)
    from PIL import Image  # pillow solo se necesita para generar el .ico

    big = render(r, 256)
    tmp = ASSETS / "_tmp256.png"
    big.save(str(tmp))
    Image.open(tmp).save(ASSETS / "app.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    tmp.unlink()
    print("Iconos generados en", ASSETS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
