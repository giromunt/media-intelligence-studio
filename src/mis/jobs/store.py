"""Almacenamiento de trabajos en el espacio de trabajo."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from mis.core.paths import safe_filename
from mis.jobs.model import Job, JobOptions, JobStatus, SourceKind, new_job_id

log = logging.getLogger(__name__)

MEDIA_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".wmv", ".flv", ".ts", ".mts", ".mpg", ".mpeg",
    ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma",
}
SUBTITLE_EXTENSIONS = {".srt", ".vtt"}


class JobStore:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)
        self.jobs_dir = self.workspace / "jobs"
        self.trash_dir = self.workspace / "papelera"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    def create(self, source_kind: SourceKind, source: str, options: JobOptions, title: str = "") -> Job:
        job_id = new_job_id()
        job_dir = self.jobs_dir / job_id
        for sub in ("source", "work", "outputs"):
            (job_dir / sub).mkdir(parents=True, exist_ok=True)
        if not title or (source_kind == SourceKind.SUBTITLES and title == Path(source).stem):
            title = Path(source).stem if source_kind != SourceKind.URL else source
            if source_kind == SourceKind.SUBTITLES:
                # «charla.en.srt» -> «charla» (el idioma ya figura en los nombres de salida)
                base, _, suffix = title.rpartition(".")
                if base and len(suffix.split("-")[0]) == 2 and suffix.split("-")[0].isalpha():
                    title = base
        job = Job(
            id=job_id,
            title=title,
            source_kind=source_kind.value,
            source=source,
            options=options,
        )
        job.dir = job_dir
        job.save()
        log.info("Trabajo creado %s (%s)", job_id, source_kind.value)
        return job

    def load(self, job_id: str) -> Job:
        return Job.load(self.jobs_dir / job_id)

    def list(self) -> list[Job]:
        jobs: list[Job] = []
        for d in sorted(self.jobs_dir.iterdir() if self.jobs_dir.exists() else []):
            if not (d / "manifest.json").exists():
                continue
            try:
                jobs.append(Job.load(d))
            except Exception:
                log.exception("Manifiesto ilegible en %s", d)
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs

    def recover_interrupted(self) -> list[Job]:
        """Marca como interrumpidos los trabajos que estaban en curso o en cola al cerrar.

        Se devuelven en el orden en que se crearon, para reanudar la cola tal cual.
        """
        recovered = []
        for job in sorted(self.list(), key=lambda j: (j.queued_at or float("inf"), j.created_at, j.id)):
            if job.status in (JobStatus.RUNNING.value, JobStatus.QUEUED.value):
                job.status = JobStatus.INTERRUPTED.value
                for rec in job.stages.values():
                    if rec.state == "running":
                        rec.state = "pending"
                        rec.message = "Interrumpido al cerrar la aplicación"
                job.save()
                recovered.append(job)
        return recovered

    def move_to_trash(self, job: Job) -> Path:
        """Retira un trabajo de la lista moviendo su carpeta a la papelera.

        Solo afecta a la carpeta del trabajo creada por la aplicación; los archivos
        originales importados por referencia no se tocan.
        """
        assert job.dir is not None
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        dest = self.trash_dir / job.dir.name
        n = 1
        while dest.exists():
            dest = self.trash_dir / f"{job.dir.name}-{n}"
            n += 1
        shutil.move(str(job.dir), str(dest))
        return dest


def classify_path(path: Path) -> SourceKind | None:
    ext = path.suffix.lower()
    if ext in MEDIA_EXTENSIONS:
        return SourceKind.FILE
    if ext in SUBTITLE_EXTENSIONS:
        return SourceKind.SUBTITLES
    return None


def output_stem(job: Job) -> str:
    base = job.source_info.get("title") or job.title or job.id
    return safe_filename(base, max_len=70)
