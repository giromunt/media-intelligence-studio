"""Punto de entrada de la aplicación de escritorio."""

from __future__ import annotations

import logging
import sys
import traceback

from mis import APP_ID, APP_NAME, __version__

log = logging.getLogger("mis")


def _install_excepthook() -> None:
    """Un error imprevisto se registra y se explica; la aplicación no se cierra."""

    def hook(exc_type, exc, tb):
        log.error("Excepción no controlada:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance():
                from mis.core import paths

                QMessageBox.warning(
                    None,
                    "Error inesperado",
                    "Se ha producido un error inesperado, pero la aplicación sigue funcionando.\n\n"
                    f"Detalle: {exc}\n\nEl registro completo está en:\n{paths.logs_dir() / 'app.log'}",
                )
        except Exception:
            pass

    sys.excepthook = hook


def main(argv: list[str] | None = None) -> int:
    from mis.core.logging_setup import setup_logging

    setup_logging()
    log.info("Iniciando %s %s (Python %s)", APP_NAME, __version__, sys.version.split()[0])

    if sys.platform.startswith("win"):
        try:  # agrupa la ventana con su propio icono en la barra de tareas
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass

    from PySide6.QtWidgets import QApplication

    from mis.core.config import load_settings
    from mis.ui.main_window import MainWindow
    from mis.ui.theme import app_icon, apply_theme

    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_ID)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(app_icon())
    apply_theme(app)
    _install_excepthook()

    settings = load_settings()
    window = MainWindow(settings)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
