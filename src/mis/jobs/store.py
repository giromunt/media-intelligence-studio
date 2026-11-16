"""Almacenamiento de trabajos en el espacio de trabajo."""

from __future__ import annotations

import logging
import os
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
BOOK_EXTENSIONS = {".epub"}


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
                self._finish_interrupted_removal(d)
                continue
            try:
                jobs.append(Job.load(d))
            except Exception:
                log.exception("Manifiesto ilegible en %s", d)
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs

    def _finish_interrupted_removal(self, d: Path) -> None:
        """Restos de un «Quitar de la lista» de v0.1–v0.4 que se quedó a medias.

        Antes se movía con copiar y borrar; con un archivo abierto, la copia
        completa llegaba a la papelera pero el original quedaba a medio borrar
        (sin manifiesto). Si la papelera tiene ya esa carpeta completa, los
        restos se apartan también a la papelera (nunca se borran).
        """
        if not d.is_dir() or not (self.trash_dir / d.name / "manifest.json").exists():
            return
        dest = self.trash_dir / f"{d.name}-restos"
        n = 1
        while dest.exists():
            dest = self.trash_dir / f"{d.name}-restos-{n}"
            n += 1
        try:
            os.rename(d, dest)
            log.info("Restos de un borrado interrumpido apartados: %s -> %s", d, dest)
        except OSError:
            pass  # sigue abierto: se intentará la próxima vez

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

        Es un único renombrado (la papelera está en el mismo disco): o se mueve todo
        o no se mueve nada. Nunca se usa «copiar y borrar» (``shutil.move``), que en
        Windows, con un archivo abierto por otro programa, dejaba la carpeta a medio
        borrar y una copia duplicada en la papelera. Si algo está abierto se lanza
        :class:`FilesInUseError` sin haber cambiado nada.
        """
        assert job.dir is not None
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        dest = self.trash_dir / job.dir.name
        n = 1
        while dest.exists():
            dest = self.trash_dir / f"{job.dir.name}-{n}"
            n += 1
        try:
            os.rename(job.dir, dest)
        except PermissionError as exc:
            raise FilesInUseError(_locked_file(job.dir)) from exc
        return dest


class FilesInUseError(OSError):
    """Algún archivo del trabajo está abierto en otro programa (Windows)."""

    def __init__(self, filename: str | None) -> None:
        super().__init__(filename or "")
        self.locked_name = filename


def _locked_file(folder: Path) -> str | None:
    """Nombre de un archivo de ``folder`` que otro proceso tiene abierto (solo para el mensaje)."""
    for p in sorted(folder.rglob("*"), key=lambda x: x.stat().st_size if x.is_file() else 0, reverse=True):
        if not p.is_file():
            continue
        try:
            with open(p, "r+b"):
                pass
        except PermissionError:
            return p.name
        except OSError:
            continue
    return None


def classify_path(path: Path) -> SourceKind | None:
    ext = path.suffix.lower()
    if ext in MEDIA_EXTENSIONS:
        return SourceKind.FILE
    if ext in SUBTITLE_EXTENSIONS:
        return SourceKind.SUBTITLES
    if ext in BOOK_EXTENSIONS:
        return SourceKind.BOOK
    return None


def output_stem(job: Job) -> str:
    base = job.source_info.get("title") or job.title or job.id
    return safe_filename(base, max_len=70)
