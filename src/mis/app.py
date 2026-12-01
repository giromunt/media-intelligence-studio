"""Punto de entrada de la aplicación de escritorio."""

from __future__ import annotations
from mis.i18n import tr

import logging
import os
import sys
import time
import traceback
from pathlib import Path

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
                    tr("Error inesperado"),
                    tr("Se ha producido un error inesperado, pero la aplicación sigue funcionando.\n\n" "Detalle: {exc}\n\nEl registro completo está en:\n{v}", exc = exc, v = paths.logs_dir() / 'app.log'),
                )
        except Exception:
            pass

    sys.excepthook = hook


def _install_qt_translation(app) -> None:
    """Botones estándar de Qt (Sí/No, Aceptar, Cancelar…) en el idioma de la interfaz."""
    try:
        from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator

        from mis import i18n

        lang = i18n.language()
        locale = {"es": QLocale(QLocale.Language.Spanish, QLocale.Country.Spain),
                  "ca": QLocale(QLocale.Language.Catalan, QLocale.Country.Spain),
                  "en": QLocale(QLocale.Language.English, QLocale.Country.UnitedKingdom)}[lang]
        QLocale.setDefault(locale)
        if lang == "en":
            return  # Qt ya está en inglés
        qt_tr = QTranslator(app)
        if qt_tr.load(locale, "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(qt_tr)
        else:
            log.info("No se han encontrado las traducciones de Qt")
    except Exception:  # noqa: BLE001 - cosmético: nunca impedir el arranque
        log.exception("Traducciones de Qt")


INSTANCE_KEY = f"{APP_ID}-instancia"


ACTIVATED, NONE, HUNG = "activada", "ninguna", "bloqueada"


def _pid_file():
    from mis.core import paths

    return paths.data_dir() / "instancia.pid"


def _activate_running_instance() -> str:
    """Si la aplicación ya está abierta, le pide que muestre su ventana. Dos copias a la vez
    compartirían la carpeta de trabajo y la cola, y podrían pisarse los trabajos.

    Devuelve ``ACTIVATED`` si la otra ventana ha contestado, ``NONE`` si no hay otra y ``HUNG``
    si existe pero no responde (antes esta copia se cerraba igualmente y parecía que la
    aplicación ya no arrancaba)."""
    from PySide6.QtNetwork import QLocalSocket

    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if not sock.waitForConnected(400):
        return NONE
    sock.write(b"mostrar")
    sock.waitForBytesWritten(400)
    answered = sock.waitForReadyRead(2500) and bytes(sock.readAll()).startswith(b"ok")
    sock.disconnectFromServer()
    return ACTIVATED if answered else HUNG


def _same_program(pid: int) -> bool:
    """El PID guardado sigue siendo esta aplicación (Windows reutiliza los números de proceso)."""
    if not sys.platform.startswith("win"):
        return False
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return False
        return Path(buf.value).name.lower() == Path(sys.executable).name.lower()
    finally:
        k32.CloseHandle(h)


def _replace_hung_instance() -> bool:
    """Ofrece cerrar la copia que no responde. ``True`` si esta copia puede seguir arrancando."""
    import subprocess

    from PySide6.QtWidgets import QMessageBox

    try:
        pid = int(_pid_file().read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        pid = 0
    known = pid > 0 and pid != os.getpid() and _same_program(pid)
    text = tr(("Media Intelligence Studio ya está abierto, pero no responde. Suele pasar cuando espera a un "
            "archivo de una unidad de red que no contesta (un NAS apagado o dormido)."))
    if not known:
        QMessageBox.warning(None, APP_NAME, text + tr("\n\nCiérralo desde el Administrador de tareas "
                            "(Ctrl+Mayús+Esc › Media Intelligence Studio › Finalizar tarea) y vuelve a abrirlo."))
        return False
    ok = QMessageBox.question(None, APP_NAME, text + tr("\n\n¿Cerrar esa ventana y abrir la aplicación de nuevo? "
                              "Los trabajos que estuvieran en marcha se reanudarán desde donde se quedaron."))
    if ok != QMessageBox.StandardButton.Yes:
        return False
    log.warning("Se cierra la copia anterior (PID %s), que no respondía", pid)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=flags, check=False)
    from PySide6.QtNetwork import QLocalSocket

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:  # esperar a que libere el nombre de la instancia
        sock = QLocalSocket()
        sock.connectToServer(INSTANCE_KEY)
        if not sock.waitForConnected(200):
            return True
        sock.abort()
        time.sleep(0.2)
    return True


def _listen_for_instances(app, window):
    from PySide6.QtCore import Qt
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer(app)
    QLocalServer.removeServer(INSTANCE_KEY)  # resto de un cierre brusco (solo afecta fuera de Windows)

    def show() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.write(b"ok")  # «sigo viva»: la otra copia ya puede cerrarse
            conn.flush()
            conn.waitForBytesWritten(200)
            conn.disconnectFromServer()
        window.setWindowState((window.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        window.show()
        window.raise_()
        window.activateWindow()

    server.newConnection.connect(show)
    if not server.listen(INSTANCE_KEY):
        log.warning("No se puede vigilar una segunda instancia: %s", server.errorString())
    try:
        _pid_file().write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        pass
    return server


def _watch_for_hangs(app) -> None:
    """Si la interfaz se queda parada más de 20 s, deja en ``logs/bloqueos.log`` dónde estaba cada
    hilo. Sin esto, un bloqueo (p. ej. esperando a una unidad de red) no deja rastro en el registro."""
    import faulthandler

    from PySide6.QtCore import QTimer

    from mis.core import paths

    try:
        fh = open(paths.logs_dir() / "bloqueos.log", "a", encoding="utf-8")  # noqa: SIM115 - abierto toda la sesión
    except OSError:
        return
    faulthandler.enable(file=fh)  # también cierres bruscos

    def beat() -> None:
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(20, repeat=False, file=fh)

    beat()
    timer = QTimer(app)
    timer.timeout.connect(beat)
    timer.start(5000)
    app._hang_watch = (timer, fh)  # noqa: SLF001 - mantener vivos


def _first_run(settings):
    """Versión instalada, primera vez: ofrecer los trabajos y ajustes de una copia portátil anterior."""
    from mis.core import migration, paths
    from mis.core.config import settings_path

    if not paths.is_installed() or settings_path().exists():
        return settings
    try:
        found = migration.find_previous_installs(migration.default_roots(settings))
    except Exception:  # noqa: BLE001 - nunca impedir que la app arranque
        log.exception("Búsqueda de instalaciones anteriores")
        return settings
    if not found:
        return settings
    from PySide6.QtWidgets import QInputDialog, QMessageBox

    if len(found) == 1:
        prev = found[0]
        ok = QMessageBox.question(
            None, tr("Trabajos anteriores"),
            tr("Se ha encontrado una copia anterior de la aplicación en:\n{label}\n\n" "¿Quieres seguir usando sus trabajos y ajustes? No se moverá ni borrará nada de esa carpeta.", label = prev.label),
        ) == QMessageBox.StandardButton.Yes
    else:
        labels = [p.label for p in found] + [tr("Empezar sin trabajos anteriores")]
        choice, ok = QInputDialog.getItem(None, tr("Trabajos anteriores"),
                                          tr("Se han encontrado copias anteriores. ¿Cuál quieres seguir usando?"),
                                          labels, 0, False)
        ok = ok and choice in labels[:-1]
        prev = found[labels.index(choice)] if ok else None
    if not ok or prev is None:
        from mis.core.config import save_settings

        save_settings(settings)  # no volver a preguntar
        return settings
    try:
        return migration.import_previous(prev)
    except OSError as exc:
        QMessageBox.warning(None, tr("Trabajos anteriores"), tr("No se han podido importar los ajustes.\n{exc}", exc = exc))
        return settings


def main(argv: list[str] | None = None) -> int:
    from mis.core.logging_setup import setup_logging

    setup_logging()
    log.info("Iniciando %s %s (Python %s)", APP_NAME, __version__, sys.version.split()[0])
    from mis import i18n

    # la ventana principal manda los ajustes (MIS_LANG es solo para los procesos auxiliares; al
    # reiniciar tras cambiar de idioma se hereda el antiguo)
    log.info("Idioma de la interfaz: %s", i18n.set_language(i18n.settings_language()))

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
    _install_qt_translation(app)
    _install_excepthook()
    _watch_for_hangs(app)

    state = _activate_running_instance()
    if state == ACTIVATED:
        log.info("Ya hay una ventana abierta: se muestra esa y esta copia termina")
        return 0
    if state == HUNG:
        log.warning("Hay otra copia abierta que no responde")
        if not _replace_hung_instance():
            return 0

    settings = _first_run(load_settings())
    window = MainWindow(settings)
    app._instance_server = _listen_for_instances(app, window)  # noqa: SLF001 - mantener vivo el servidor
    window.show()
    code = app.exec()
    if getattr(window, "restart_requested", False):
        _restart(app)
    return code


def _restart(app) -> None:
    """Vuelve a abrir la aplicación (p. ej. tras cambiar el idioma de la interfaz)."""
    from PySide6.QtCore import QProcess

    server = getattr(app, "_instance_server", None)
    if server is not None:
        server.close()  # que la copia nueva no encuentre a esta y se cierre
    os.environ.pop("MIS_LANG", None)  # que la copia nueva lea el idioma de los ajustes
    if getattr(sys, "frozen", False):
        program, args = sys.executable, sys.argv[1:]
    else:
        program, args = sys.executable, ["-m", "mis", *sys.argv[1:]]
    if not QProcess.startDetached(program, args):
        log.warning("No se ha podido volver a abrir la aplicación")


if __name__ == "__main__":
    raise SystemExit(main())
