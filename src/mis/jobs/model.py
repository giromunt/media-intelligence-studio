"""Manifiesto persistente de cada trabajo (``manifest.json``).

Cada trabajo vive en ``<workspace>/jobs/<id>/`` con esta estructura:

    manifest.json        estado, parámetros, etapas, salidas, versiones
    job.log              registro legible del trabajo
    source/              fuente descargada o copiada (si procede)
    work/                intermedios: audio.wav, transcript*.json, translations/
    outputs/             entregables: TXT, SRT, VTT, JSON, MP4/MKV

Las rutas internas se guardan relativas a la carpeta del trabajo para que el
espacio de trabajo pueda moverse de disco.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from enum import Enum
from pathlib import Path

from mis import __version__
from mis.core.config import atomic_write_text, read_text_with_retry

SCHEMA_VERSION = 1


class Stage(str, Enum):
    ACQUIRE = "acquire"
    AUDIO = "audio"
    TRANSCRIBE = "transcribe"
    TRANSLATE = "translate"
    EXPORT = "export"
    VIDEO = "video"
    CAPTURES = "captures"
    VISION = "vision"
    REPORT = "report"


STAGE_ORDER = [Stage.ACQUIRE, Stage.AUDIO, Stage.TRANSCRIBE, Stage.TRANSLATE, Stage.EXPORT, Stage.VIDEO,
               Stage.CAPTURES, Stage.VISION, Stage.REPORT]
ANALYSIS_STAGES = (Stage.CAPTURES, Stage.VISION, Stage.REPORT)

STAGE_LABELS = {
    Stage.ACQUIRE: "Obtención de la fuente",
    Stage.AUDIO: "Extracción de audio",
    Stage.TRANSCRIBE: "Transcripción",
    Stage.TRANSLATE: "Traducción",
    Stage.EXPORT: "Exportación de subtítulos",
    Stage.VIDEO: "Vídeo con subtítulos",
    Stage.CAPTURES: "Detección de capturas",
    Stage.VISION: "Análisis de imágenes",
    Stage.REPORT: "Informe",
}

# Verbo mostrado en la cola mientras la etapa está en curso (spec 4.6).
STAGE_ACTIVITY = {
    Stage.ACQUIRE: "Preparando",
    Stage.AUDIO: "Preparando audio",
    Stage.TRANSCRIBE: "Transcribiendo",
    Stage.TRANSLATE: "Traduciendo",
    Stage.EXPORT: "Exportando",
    Stage.VIDEO: "Generando vídeo",
    Stage.CAPTURES: "Buscando capturas",
    Stage.VISION: "Analizando imágenes",
    Stage.REPORT: "Redactando informe",
}


class StageState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"  # no aplica a este trabajo
    ERROR = "error"
    CANCELLED = "cancelled"


class JobStatus(str, Enum):
    PENDING = "pending"  # creado, aún no encolado
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    ERROR = "error"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # la aplicación se cerró durante el proceso


STATUS_LABELS = {
    JobStatus.PENDING: "Pendiente",
    JobStatus.QUEUED: "En cola",
    JobStatus.RUNNING: "En curso",
    JobStatus.COMPLETED: "Completado",
    JobStatus.ERROR: "Error",
    JobStatus.CANCELLED: "Cancelado",
    JobStatus.INTERRUPTED: "Interrumpido",
}


class SourceKind(str, Enum):
    URL = "url"
    FILE = "file"  # vídeo o audio local
    SUBTITLES = "subtitles"  # solo un archivo VTT/SRT, sin medio


VIDEO_MODES = ("none", "burn", "soft", "both")


@dataclass
class JobOptions:
    source_language: str | None = None  # None = detección automática
    whisper_model: str = "medium"
    target_languages: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=lambda: ["txt", "srt", "vtt"])
    video_mode: str = "none"  # none | burn | soft | both
    burn_language: str = ""  # "" = primer idioma destino o, si no hay, el original
    soft_container: str = "mp4"  # mp4 | mkv
    download_quality: str = "1080"
    subtitle_path: str = ""  # VTT/SRT existente a usar en lugar de Whisper
    # --- Análisis (v0.3) ---
    analysis_mode: str = "none"  # none | summary | multimodal | guide
    report_language: str = ""  # "" = castellano
    report_formats: list[str] = field(default_factory=lambda: ["docx", "pdf"])
    include_timestamps: bool = False
    capture_sensitivity: float = 0.5

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "JobOptions":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_job_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


@dataclass
class StageRecord:
    state: str = StageState.PENDING.value
    key: str = ""  # huella de parámetros y entradas: si coincide, se reutiliza
    started_at: str = ""
    finished_at: str = ""
    message: str = ""
    info: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "StageRecord":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


@dataclass
class OutputFile:
    kind: str  # txt | srt | vtt | json | mp4 | mkv
    path: str  # relativa al trabajo
    language: str | None = None
    variant: str = ""  # original | translated | burned | soft
    label: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "OutputFile":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Job:
    id: str
    title: str
    source_kind: str
    source: str  # URL o ruta original absoluta
    options: JobOptions
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    status: str = JobStatus.PENDING.value
    current_stage: str = ""
    error: dict = field(default_factory=dict)
    media_path: str = ""  # relativa al trabajo o absoluta si se referencia sin copiar
    source_info: dict = field(default_factory=dict)  # metadatos yt-dlp / ffprobe
    detected_language: str | None = None
    stages: dict[str, StageRecord] = field(default_factory=dict)
    outputs: list[OutputFile] = field(default_factory=list)
    engines: dict = field(default_factory=dict)
    force_stages: list[str] = field(default_factory=list)  # etapas a rehacer en la próxima ejecución
    external_request: dict = field(default_factory=dict)  # permiso de un solo uso para IA externa
    app_version: str = __version__
    dir: Path | None = None  # no se serializa

    # ------------------------------------------------------------------
    def stage(self, stage: Stage) -> StageRecord:
        rec = self.stages.get(stage.value)
        if rec is None:
            rec = StageRecord()
            self.stages[stage.value] = rec
        return rec

    @property
    def status_enum(self) -> JobStatus:
        return JobStatus(self.status)

    def path(self, rel: str | Path) -> Path:
        assert self.dir is not None
        p = Path(rel)
        return p if p.is_absolute() else self.dir / p

    def rel(self, p: Path) -> str:
        assert self.dir is not None
        try:
            return Path(p).resolve().relative_to(self.dir.resolve()).as_posix()
        except ValueError:
            return str(p)

    @property
    def work_dir(self) -> Path:
        return self.path("work")

    @property
    def outputs_dir(self) -> Path:
        return self.path("outputs")

    @property
    def source_dir(self) -> Path:
        return self.path("source")

    def media_file(self) -> Path | None:
        return self.path(self.media_path) if self.media_path else None

    def has_media(self) -> bool:
        return self.source_kind != SourceKind.SUBTITLES.value

    def has_video_stream(self) -> bool:
        return bool(self.source_info.get("has_video"))

    def wants_captures(self) -> bool:
        return self.options.analysis_mode in ("multimodal", "guide")

    def report_language(self) -> str:
        return self.options.report_language or "es"

    def original_language(self) -> str | None:
        return self.options.source_language or self.detected_language

    def effective_targets(self) -> list[str]:
        orig = self.original_language()
        seen: list[str] = []
        for t in self.options.target_languages:
            if t and t != orig and t not in seen:
                seen.append(t)
        return seen

    # ------------------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "schema": SCHEMA_VERSION,
            "id": self.id,
            "title": self.title,
            "source_kind": self.source_kind,
            "source": self.source,
            "options": self.options.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status,
            "current_stage": self.current_stage,
            "error": self.error,
            "media_path": self.media_path,
            "source_info": self.source_info,
            "detected_language": self.detected_language,
            "stages": {k: asdict(v) for k, v in self.stages.items()},
            "outputs": [asdict(o) for o in self.outputs],
            "engines": self.engines,
            "force_stages": self.force_stages,
            "external_request": self.external_request,
            "app_version": self.app_version,
        }

    @classmethod
    def from_dict(cls, d: dict, job_dir: Path | None = None) -> "Job":
        job = cls(
            id=d["id"],
            title=d.get("title", d["id"]),
            source_kind=d.get("source_kind", SourceKind.FILE.value),
            source=d.get("source", ""),
            options=JobOptions.from_dict(d.get("options", {})),
            created_at=d.get("created_at", now_iso()),
            updated_at=d.get("updated_at", now_iso()),
            status=d.get("status", JobStatus.PENDING.value),
            current_stage=d.get("current_stage", ""),
            error=d.get("error", {}) or {},
            media_path=d.get("media_path", ""),
            source_info=d.get("source_info", {}) or {},
            detected_language=d.get("detected_language"),
            stages={k: StageRecord.from_dict(v) for k, v in (d.get("stages") or {}).items()},
            outputs=[OutputFile.from_dict(o) for o in d.get("outputs", [])],
            engines=d.get("engines", {}) or {},
            force_stages=list(d.get("force_stages", []) or []),
            external_request=dict(d.get("external_request", {}) or {}),
            app_version=d.get("app_version", __version__),
        )
        job.dir = job_dir
        return job

    def save(self) -> None:
        assert self.dir is not None
        self.updated_at = now_iso()
        atomic_write_text(self.dir / "manifest.json", json.dumps(self.to_dict(), ensure_ascii=False, indent=2))

    @classmethod
    def load(cls, job_dir: Path) -> "Job":
        data = json.loads(read_text_with_retry(job_dir / "manifest.json"))
        return cls.from_dict(data, job_dir)
