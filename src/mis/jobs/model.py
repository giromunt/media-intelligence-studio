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
from mis.i18n import tr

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
    CLIP = "clip"
    AUDIO = "audio"
    TRANSCRIBE = "transcribe"
    SPEAKERS = "speakers"
    TRANSLATE = "translate"
    EXPORT = "export"
    CAPTURES = "captures"
    ANALYSIS = "analysis"
    DOCUMENTS = "documents"
    VIDEO = "video"


STAGE_ORDER = [Stage.ACQUIRE, Stage.CLIP, Stage.AUDIO, Stage.TRANSCRIBE, Stage.SPEAKERS, Stage.TRANSLATE, Stage.EXPORT,
               Stage.CAPTURES, Stage.ANALYSIS, Stage.DOCUMENTS, Stage.VIDEO]

STAGE_LABELS = {
    Stage.ACQUIRE: tr("Obtención de la fuente"),
    Stage.CLIP: tr("Recorte"),
    Stage.AUDIO: tr("Extracción de audio"),
    Stage.TRANSCRIBE: tr("Transcripción"),
    Stage.SPEAKERS: tr("Identificación de hablantes"),
    Stage.TRANSLATE: tr("Traducción"),
    Stage.EXPORT: tr("Exportación de subtítulos"),
    Stage.CAPTURES: tr("Capturas de diapositivas y gráficos"),
    Stage.ANALYSIS: tr("Análisis con IA local"),
    Stage.DOCUMENTS: tr("Documentos Word y PDF"),
    Stage.VIDEO: tr("Vídeo y audio finales"),
}

# Verbo mostrado en la cola mientras la etapa está en curso (spec 4.6).
STAGE_ACTIVITY = {
    Stage.ACQUIRE: tr("Preparando"),
    Stage.CLIP: tr("Recortando"),
    Stage.AUDIO: tr("Preparando audio"),
    Stage.TRANSCRIBE: tr("Transcribiendo"),
    Stage.SPEAKERS: tr("Identificando hablantes"),
    Stage.TRANSLATE: tr("Traduciendo"),
    Stage.EXPORT: tr("Exportando"),
    Stage.CAPTURES: tr("Buscando capturas"),
    Stage.ANALYSIS: tr("Analizando"),
    Stage.DOCUMENTS: tr("Creando documentos"),
    Stage.VIDEO: tr("Generando vídeo"),
}

# Etapas que solo existen en el modo «Subtítulos y transcripción».
SUBTITLE_STAGES = (Stage.AUDIO, Stage.TRANSCRIBE, Stage.SPEAKERS, Stage.TRANSLATE, Stage.EXPORT,
                   Stage.CAPTURES, Stage.ANALYSIS, Stage.DOCUMENTS)

DOC_FORMATS = ("docx", "pdf")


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
    JobStatus.PENDING: tr("Pendiente"),
    JobStatus.QUEUED: tr("En cola"),
    JobStatus.RUNNING: tr("En curso"),
    JobStatus.COMPLETED: tr("Completado"),
    JobStatus.ERROR: tr("Error"),
    JobStatus.CANCELLED: tr("Cancelado"),
    JobStatus.INTERRUPTED: tr("Interrumpido"),
}


class SourceKind(str, Enum):
    URL = "url"
    FILE = "file"  # vídeo o audio local
    SUBTITLES = "subtitles"  # solo un archivo VTT/SRT, sin medio
    BOOK = "book"  # libro EPUB que se traduce conservando el formato (v0.7)


MODES = ("subtitles", "media")  # subtítulos y transcripción | solo vídeo o audio
VIDEO_OUTPUTS = ("plain", "soft", "burn")  # sin subtítulos | pistas seleccionables | incrustados
VIDEO_FORMATS = ("mp4", "mkv", "mov", "webm")
AUDIO_FORMATS = ("mp3", "m4a", "wav")


@dataclass
class JobOptions:
    mode: str = "subtitles"
    source_language: str | None = None  # None = detección automática
    whisper_model: str = "medium"
    target_languages: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=lambda: ["txt", "srt", "vtt"])
    video_outputs: list[str] = field(default_factory=list)
    output_format: str = "mp4"  # mp4 | mkv | mov | webm (+ mp3 | m4a | wav en modo media)
    burn_language: str = ""  # "" = primer idioma destino o, si no hay, el original
    download_quality: str = "1080"
    subtitle_path: str = ""  # VTT/SRT existente a usar en lugar de Whisper
    trim_start: float | None = None  # segundos sobre el original; None = desde el principio
    trim_end: float | None = None  # None = hasta el final
    trim_exact: bool = True  # exacto (recodifica) | rápido (sin recodificar, en fotogramas clave)
    section_download: bool = True  # con un enlace, descargar solo el tramo recortado
    # --- Documentos e informes (cada uno opcional e independiente) ---
    doc_transcript: bool = False  # transcripción en Word/PDF
    doc_transcript_translations: bool = True  # … y una por cada traducción
    doc_summary: bool = False  # resumen ejecutivo, puntos clave y citas
    doc_report: bool = False  # informe con capturas
    doc_guide: bool = False  # guía paso a paso con capturas
    doc_formats: list[str] = field(default_factory=lambda: ["docx", "pdf"])
    doc_timestamps: bool = True  # mostrar minutos en los documentos
    doc_language: str = "es"  # idioma de resumen, informe y guía
    captures: bool = False  # guardar las capturas como imágenes
    describe_captures: bool = True  # describir capturas con IA (visión)
    # v0.5: hablantes y glosarios del trabajo
    speakers: bool = False  # identificar quién habla (diarización local)
    num_speakers: int = 0  # 0 = automático
    speaker_in_subtitles: bool = False  # «Nombre:» en SRT/VTT y vídeos (TXT y Word siempre lo llevan)
    vocabulary: str = ""  # nombres y términos que Whisper debe escribir así
    glossary: str = ""  # «término = traducción», se suma al glosario general

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def wants_analysis(self) -> bool:
        return not self.media_only and (self.doc_summary or self.doc_report or self.doc_guide)

    @property
    def wants_captures(self) -> bool:
        return not self.media_only and (self.captures or self.doc_report or self.doc_guide)

    @property
    def wants_documents(self) -> bool:
        return not self.media_only and bool(self.doc_formats) and (self.doc_transcript or self.wants_analysis)

    @property
    def trimmed(self) -> bool:
        return self.trim_start is not None or self.trim_end is not None

    @property
    def media_only(self) -> bool:
        return self.mode == "media"

    @property
    def is_audio_format(self) -> bool:
        return self.output_format in AUDIO_FORMATS

    @classmethod
    def from_dict(cls, d: dict) -> "JobOptions":
        d = dict(d or {})
        # Compatibilidad con manifiestos v0.1/v0.2 (video_mode + soft_container).
        if "video_outputs" not in d and "video_mode" in d:
            d["video_outputs"] = {"none": [], "soft": ["soft"], "burn": ["burn"], "both": ["soft", "burn"]}.get(
                d.get("video_mode") or "none", [])
            if d.get("soft_container") in VIDEO_FORMATS and "soft" in d["video_outputs"]:
                d["output_format"] = d["soft_container"]
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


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
    queued_at: float = 0.0  # instante exacto en que entró en la cola (para reanudar en orden)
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

    # --- Recorte -----------------------------------------------------------
    def section(self) -> tuple[float, float] | None:
        """Tramo [inicio, fin] del original que contiene el archivo descargado, si solo se bajó un tramo."""
        sec = self.source_info.get("section")
        return (float(sec[0]), float(sec[1])) if sec else None

    def media_offset(self) -> float:
        """Segundo del original en el que empieza el archivo de trabajo."""
        sec = self.section()
        return sec[0] if sec else 0.0

    def clip_info(self) -> dict:
        return self.source_info.get("clip") or {}

    def work_media(self) -> Path | None:
        """Medio sobre el que se trabaja: el recorte si existe; si no, la fuente."""
        clip = self.clip_info().get("path")
        if clip and self.path(clip).exists():
            return self.path(clip)
        return self.media_file()

    def visible_stages(self) -> list[Stage]:
        """Etapas que tienen sentido con las opciones de este trabajo (para la interfaz)."""
        o = self.options
        out = []
        if self.is_book:
            return [Stage.ACQUIRE, Stage.TRANSLATE]
        for st in STAGE_ORDER:
            if self.stage(st).state in ("error", "running"):
                out.append(st)  # nunca ocultar dónde está o dónde falló
                continue
            if o.media_only and st in SUBTITLE_STAGES:
                continue
            if st == Stage.CLIP and not o.trimmed:
                continue
            if st == Stage.TRANSLATE and not o.target_languages:
                continue
            if st == Stage.SPEAKERS and not o.speakers:
                continue
            if st == Stage.CAPTURES and not o.wants_captures:
                continue
            if st == Stage.ANALYSIS and not o.wants_analysis:
                continue
            if st == Stage.DOCUMENTS and not o.wants_documents:
                continue
            if st == Stage.VIDEO and not o.media_only and not o.video_outputs:
                continue
            if st == Stage.EXPORT and not o.formats and not o.media_only:
                continue
            out.append(st)
        return out

    def work_duration(self) -> float:
        clip = self.clip_info()
        if clip.get("duration"):
            return float(clip["duration"])
        return float(self.source_info.get("duration") or 0)

    @property
    def is_book(self) -> bool:
        return self.source_kind == SourceKind.BOOK.value

    def doc_time_offset(self) -> float:
        """Segundo del vídeo original en el que empieza el archivo de trabajo (para mostrar minutos)."""
        clip = self.clip_info()
        return float(clip["start"]) if clip and clip.get("start") is not None else self.media_offset()

    def player_offset(self) -> float:
        """Desplazamiento entre los tiempos de los subtítulos y el archivo que reproduce el editor."""
        clip = self.clip_info()
        return float(clip.get("start", self.media_offset())) - self.media_offset() if clip else 0.0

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
            "queued_at": self.queued_at,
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
            queued_at=float(d.get("queued_at") or 0.0),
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
