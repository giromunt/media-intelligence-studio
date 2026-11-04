"""Transcripción con Whisper ejecutado en un proceso aislado (whisper_worker.py)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.errors import DependencyError, TranscriptionError
from mis.core.process import child_env, run_process
from mis.engines import tools
from mis.subtitles.formats import normalize
from mis.subtitles.model import Segment, SubtitleDocument

log = logging.getLogger(__name__)

# El worker vive solo en su carpeta: al ejecutarse por ruta, Python añade esa
# carpeta a sys.path y así no puede haber choques de nombres (p. ej. ffmpeg.py).
WORKER = Path(__file__).with_name("worker") / "whisper_worker.py"

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3", "turbo"]
MODEL_HINTS = {
    "tiny": "muy rápido, calidad baja",
    "base": "rápido, calidad básica",
    "small": "equilibrado",
    "medium": "recomendado (calidad alta, lento en CPU)",
    "large-v3": "máxima calidad, muy lento en CPU y ~10 GB de RAM",
    "turbo": "rápido y preciso; no traduce",
}

ProgressCb = Callable[[float | None, str], None]
SegmentCb = Callable[[Segment], None]

_ERROR_TEXT = {
    "backend_missing": (
        "Whisper no está instalado en el intérprete de Python configurado.",
        "Revisa Ajustes › Whisper (intérprete de Python). Por defecto se usa D:\\Whisper\\.venv.",
    ),
    "model_missing": (
        "El modelo de Whisper elegido no está instalado.",
        "Elige un modelo ya instalado, indica la carpeta de modelos o activa «Permitir descargar modelos» en Ajustes › Whisper.",
    ),
    "model_unknown": ("Nombre de modelo de Whisper no reconocido.", "Elige un modelo de la lista."),
    "memory": (
        "No hay memoria suficiente para este modelo de Whisper.",
        "Cierra otras aplicaciones o elige un modelo más pequeño (small o base).",
    ),
    "bad_audio": ("El audio intermedio no tiene el formato esperado.", "Vuelve a procesar el trabajo."),
}


@dataclass
class TranscriptionRequest:
    audio: Path
    output: Path
    model: str
    language: str | None
    duration: float
    partial: Path | None = None


class Transcriber:
    def __init__(self, settings: Settings, python: Path | None = None, worker: Path | None = None) -> None:
        self.settings = settings
        self.python = python or tools.whisper_python(settings)
        self.worker = worker or WORKER
        if not self.python:
            raise DependencyError(
                "No se encuentra un intérprete de Python con Whisper.",
                hint="Indica en Ajustes › Whisper la ruta de python.exe (p. ej. D:\\Whisper\\.venv\\Scripts\\python.exe).",
            )

    def build_args(self, req: TranscriptionRequest) -> list[str]:
        s = self.settings
        return [
            str(self.python), "-u", str(self.worker),
            "--audio", str(req.audio),
            "--output", str(req.output),
            "--model", req.model,
            "--backend", s.whisper_backend or "auto",
            "--language", req.language or "auto",
            "--model-dir", s.whisper_model_dir or "",
            "--allow-download", "1" if s.whisper_allow_download else "0",
            "--threads", str(int(s.whisper_threads or 0)),
            "--compute-type", s.faster_whisper_compute_type or "int8",
            "--partial", str(req.partial or ""),
        ]

    def transcribe(
        self,
        req: TranscriptionRequest,
        cancel: CancelToken | None = None,
        progress: ProgressCb | None = None,
        on_segment: SegmentCb | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> SubtitleDocument:
        state: dict = {"error": None, "info": {}, "count": 0}

        def handle(line: str) -> None:
            try:
                ev = json.loads(line)
            except ValueError:
                if on_log and line.strip():
                    on_log(line)
                return
            kind = ev.get("type")
            if kind == "segment":
                seg = Segment(float(ev["start"]), float(ev["end"]), str(ev.get("text", "")))
                state["count"] += 1
                if on_segment:
                    on_segment(seg)
                if progress:
                    if req.duration > 0:
                        progress(min(1.0, seg.end / req.duration), f"Transcribiendo · {state['count']} segmentos")
                    else:
                        progress(None, f"Transcribiendo · {state['count']} segmentos")
            elif kind == "status":
                if progress:
                    progress(None, ev.get("message", ""))
                if on_log:
                    on_log(ev.get("message", ""))
            elif kind == "info":
                state["info"] = ev
                if on_log:
                    on_log(f"Motor: {ev.get('backend')} · modelo {ev.get('model')} · {ev.get('versions', {})}")
            elif kind == "error":
                state["error"] = ev

        stderr_lines: list[str] = []
        res = run_process(
            self.build_args(req),
            on_stdout=handle,
            on_stderr=stderr_lines.append,
            cancel=cancel,
            env=child_env(),
            tail=200,
            tool_name="Whisper",
        )
        err = state["error"]
        if err or not res.ok:
            code = (err or {}).get("code", "unexpected")
            message, hint = _ERROR_TEXT.get(code, ("La transcripción ha fallado.", "Consulta el registro del trabajo."))
            detail = ((err or {}).get("message", "") + "\n" + "\n".join(stderr_lines[-40:])).strip()
            if code == "unexpected" and _looks_like_oom(detail):
                message, hint = _ERROR_TEXT["memory"]
            raise TranscriptionError(message, hint=hint, detail=detail)
        if not req.output.exists():
            raise TranscriptionError("Whisper terminó sin generar resultados.", detail="\n".join(stderr_lines[-40:]))
        data = json.loads(req.output.read_text(encoding="utf-8"))
        doc = SubtitleDocument(
            normalize([Segment.from_dict(s) for s in data.get("segments", [])]),
            data.get("language"),
            dict(data.get("meta", {})),
        )
        doc.meta.setdefault("engine", state["info"].get("backend"))
        doc.meta["python"] = str(self.python)
        return doc


def _looks_like_oom(text: str) -> bool:
    t = text.lower()
    return "out of memory" in t or "memoryerror" in t or "cannot allocate" in t
