"""Transcripción con Whisper ejecutado en un proceso aislado (whisper_worker.py)."""

from __future__ import annotations
from mis.i18n import tr

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.errors import DependencyError, TranscriptionError
from mis.core.process import child_env, run_process
from mis.engines import fastwhisper, tools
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
    "medium": "recomendado",
    "large-v3": "máxima calidad, muy lento",
    "turbo": "rápido y preciso",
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
    vocabulary: str = ""  # nombres y términos del trabajo (contexto para Whisper)


class Transcriber:
    def __init__(self, settings: Settings, python: Path | None = None, worker: Path | None = None) -> None:
        self.settings = settings
        self.worker = worker or WORKER
        self._python = python

    def engine(self, model: str) -> fastwhisper.Engine:
        if self._python:
            return fastwhisper.Engine(self.settings.whisper_backend or "auto", self._python)
        return fastwhisper.select_engine(self.settings, model)

    def build_args(self, req: TranscriptionRequest, engine: fastwhisper.Engine | None = None) -> list[str]:
        s = self.settings
        engine = engine or self.engine(req.model)
        self.python = engine.python
        if engine.backend == "faster-whisper" and tools.is_frozen() and not self._python:
            prefix = tools.app_worker_command("whisper")  # versión instalada: mis-worker.exe whisper
        else:
            prefix = [str(engine.python), "-u", str(self.worker)]
        return [
            *prefix,
            "--audio", str(req.audio),
            "--output", str(req.output),
            "--model", req.model,
            "--model-path", engine.model_path,
            "--backend", engine.backend,
            "--language", req.language or "auto",
            "--model-dir", tools.whisper_model_dir(s, req.model),
            "--allow-download", "1" if s.whisper_allow_download else "0",
            "--threads", str(int(s.whisper_threads or 0)),
            "--compute-type", s.faster_whisper_compute_type or "int8",
            "--partial", str(req.partial or ""),
            "--vocabulary", req.vocabulary,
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
                        progress(min(1.0, seg.end / req.duration), tr("Transcribiendo · {v} segmentos", v = state['count']))
                    else:
                        progress(None, tr("Transcribiendo · {v} segmentos", v = state['count']))
            elif kind == "status":
                if progress:
                    progress(None, ev.get("message", ""))
                if on_log:
                    on_log(ev.get("message", ""))
            elif kind == "info":
                state["info"] = ev
                if on_log:
                    on_log(tr("Motor: {v} · modelo {v2} · {v3}", v = ev.get('backend'), v2 = ev.get('model'), v3 = ev.get('versions', {})))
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
            raise TranscriptionError(tr("Whisper terminó sin generar resultados."), detail="\n".join(stderr_lines[-40:]))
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
