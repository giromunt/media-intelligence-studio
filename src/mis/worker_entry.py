"""``mis-worker.exe``: procesos auxiliares de la versión instalada.

En la aplicación empaquetada no hay un ``python.exe`` suelto, así que los
procesos que en la copia de código fuente se lanzan con el intérprete
(transcripción rápida, hablantes, yt-dlp, descarga de modelos, línea de
órdenes) se lanzan con este ejecutable de consola:

    mis-worker.exe whisper  --audio … (faster-whisper)
    mis-worker.exe diarize  --audio …
    mis-worker.exe yt-dlp   <argumentos de yt-dlp>
    mis-worker.exe fw-download <modelo> <carpeta>
    mis-worker.exe cli      <diagnose | process …>
    mis-worker.exe selftest  (comprueba que el paquete está completo)
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path


def _worker_script(name: str) -> Path:
    from mis.engines import tools

    return tools.WORKER_DIR / tools.WORKER_SCRIPTS[name]


def _run_script(path: Path, argv: list[str]) -> int:
    sys.argv = [str(path), *argv]
    try:
        runpy.run_path(str(path), run_name="__main__")
    except SystemExit as exc:
        return int(exc.code or 0) if not isinstance(exc.code, str) else 1
    return 0


def selftest() -> int:
    """Importa todo lo que la app necesita y abre la ventana sin mostrarla."""
    import importlib
    import os

    mods = ["faster_whisper", "ctranslate2", "sentencepiece", "lxml.etree", "yaml", "ctranslate2.converters.opus_mt", "sherpa_onnx", "onnxruntime", "numpy", "docx", "yt_dlp", "spylls.hunspell",
            "PySide6.QtWidgets", "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "mis.ui.main_window"]
    failed = []
    for m in mods:
        try:
            importlib.import_module(m)
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{m}: {type(exc).__name__}: {exc}")
    from mis.engines import tools

    for name in tools.WORKER_SCRIPTS:
        if not _worker_script(name).is_file():
            failed.append(f"falta el script {name}")
    if tools.find_deno() is None:
        failed.append("falta deno")
    from mis.engines import laughs

    if tools.is_frozen() and not laughs.available():
        failed.append("falta el modelo de risas (YAMNet)")
    if not failed:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from mis.core.config import Settings
        from mis.jobs.queue import JobQueue
        from mis.jobs.store import JobStore
        from mis.ui.main_window import MainWindow
        from mis.ui.theme import apply_theme

        import tempfile

        app = QApplication([])
        apply_theme(app)
        s = Settings(workspace_dir=tempfile.mkdtemp())
        store = JobStore(s.resolved_workspace())
        w = MainWindow(s, store, JobQueue(store, lambda: s), run_diagnostics=False)
        w.show()
        app.processEvents()
        w.close()
    for f in failed:
        print("ERROR", f)
    print("selftest", "OK" if not failed else "FALLO")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd in ("whisper", "diarize", "laughs"):
        return _run_script(_worker_script(cmd), rest)
    if cmd == "yt-dlp":
        import yt_dlp

        sys.argv = ["yt-dlp", *rest]
        try:
            yt_dlp.main(rest)
        except SystemExit as exc:
            return int(exc.code or 0) if not isinstance(exc.code, str) else 1
        return 0
    if cmd == "fw-download":
        from faster_whisper import download_model

        print(download_model(rest[0], output_dir=rest[1]), flush=True)
        return 0
    if cmd == "cli":
        from mis.cli import main as cli_main

        return cli_main(rest)
    if cmd == "selftest":
        return selftest()
    print(f"Orden desconocida: {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
