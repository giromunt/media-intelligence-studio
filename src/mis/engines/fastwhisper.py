"""faster-whisper (CTranslate2): Whisper 3–4 veces más rápido en CPU.

Se ejecuta con el Python de la aplicación (``faster-whisper`` está en
``requirements.txt``). Los modelos convertidos se guardan en
``data/models/faster-whisper/<modelo>`` y **solo se descargan cuando el usuario
lo pide** (botón en Ajustes › Whisper o ``mis_cli fw-download``): es una
operación externa contra huggingface.co. Mientras no haya modelo, la app sigue
usando openai-whisper de ``D:\\Whisper\\.venv`` como hasta ahora.
"""

from __future__ import annotations
from mis.i18n import tr

import importlib.util
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis.core import paths
from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.errors import DependencyError
from mis.core.process import child_env, run_process
from mis.engines import tools

# Tamaño aproximado de la descarga (MB) para avisar antes de descargar.
DOWNLOAD_MB = {"tiny": 75, "base": 145, "small": 485, "medium": 1530, "large-v3": 3100, "turbo": 1620}

SOURCE_HOST = "huggingface.co"


def package_available() -> bool:
    if tools.is_frozen():
        return True  # incluido en la versión instalada (lo usa mis-worker.exe)
    return importlib.util.find_spec("faster_whisper") is not None


def models_root(settings: Settings) -> Path:
    return Path(settings.fw_model_dir) if settings.fw_model_dir else paths.data_dir() / "models" / "faster-whisper"


def model_path(settings: Settings, model: str) -> Path:
    return models_root(settings) / model


def model_ready(settings: Settings, model: str) -> bool:
    p = model_path(settings, model)
    return (p / "model.bin").is_file() and (p / "config.json").is_file()


def installed_models(settings: Settings) -> list[str]:
    root = models_root(settings)
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir() if d.is_dir() and model_ready(settings, d.name))


@dataclass
class Engine:
    backend: str  # "faster-whisper" | "openai-whisper"
    python: Path
    model_path: str = ""  # carpeta local del modelo (faster-whisper)

    @property
    def label(self) -> str:
        return "faster-whisper" if self.backend == "faster-whisper" else "Whisper (openai)"


def select_engine(settings: Settings, model: str) -> Engine:
    """Motor efectivo para ``model`` según Ajustes › Whisper.

    - ``auto``: faster-whisper si el paquete está instalado y el modelo
      descargado; si no, openai-whisper en el Python configurado.
    - ``faster-whisper``: obligatorio; error claro si falta algo.
    - ``openai-whisper``: el comportamiento de v0.1–v0.3.
    """
    choice = settings.whisper_backend or "auto"
    if choice in ("auto", "faster-whisper"):
        if package_available() and model_ready(settings, model):
            return Engine("faster-whisper", Path(tools.console_python()), str(model_path(settings, model)))
        if choice == "faster-whisper":
            if not package_available():
                raise DependencyError(
                    tr("faster-whisper no está instalado en la aplicación."),
                    hint=tools.repair_hint() + tr(" O elige «openai-whisper» en Ajustes › Whisper."),
                )
            raise DependencyError(
                tr("El modelo «{model}» de faster-whisper no está descargado.", model = model),
                hint=tr("Descárgalo en Ajustes › Whisper › «Descargar modelo rápido» o elige otro motor."),
            )
    py = tools.whisper_python(settings)
    if not py:
        raise DependencyError(
            tr("No se encuentra un intérprete de Python con Whisper."),
            hint=tr("Indica en Ajustes › Whisper la ruta de python.exe (p. ej. D:\\Whisper\\.venv\\Scripts\\python.exe) "
                 "o descarga el modelo rápido (faster-whisper)."),
        )
    return Engine("openai-whisper", Path(py))


_DOWNLOAD_SCRIPT = (
    "import sys\n"
    "from faster_whisper import download_model\n"
    "print(download_model(sys.argv[1], output_dir=sys.argv[2]), flush=True)\n"
)


def download(settings: Settings, model: str, cancel: CancelToken | None = None,
             on_log: Callable[[str], None] | None = None) -> Path:
    """Descarga el modelo (operación externa explícita). Atómico: carpeta temporal + renombrado."""
    if not package_available():
        raise DependencyError(tr("faster-whisper no está instalado en la aplicación."),
                              hint=tools.repair_hint())
    dest = model_path(settings, model)
    tmp = dest.with_name(dest.name + ".descargando")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    if tools.is_frozen():
        args = [*tools.app_worker_command("fw-download"), model, str(tmp)]
    else:
        args = [tools.console_python(), "-c", _DOWNLOAD_SCRIPT, model, str(tmp)]
    try:
        res = run_process(args, on_stderr=on_log, cancel=cancel, env=child_env(), tail=60, tool_name="faster-whisper")
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)  # descarga cancelada: no dejar restos
        raise
    if not res.ok or not (tmp / "model.bin").is_file():
        detail = res.stderr_text()
        shutil.rmtree(tmp, ignore_errors=True)
        raise DependencyError(
            tr("No se ha podido descargar el modelo «{model}».", model = model),
            hint=tr("Comprueba la conexión a Internet (se descarga de {SOURCE_HOST}) y el espacio libre en disco.", SOURCE_HOST = SOURCE_HOST),
            detail=str(detail),
        )
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    tmp.replace(dest)
    return dest
