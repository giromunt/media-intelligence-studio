"""Cola de trabajos no bloqueante para la interfaz Qt.

Un único hilo de trabajo procesa los trabajos de uno en uno (objetivo: CPU y
16 GB de RAM). La interfaz recibe los eventos como señales Qt, que se entregan
en el hilo principal.
"""

from __future__ import annotations

import collections
import logging
import threading
import time

from PySide6.QtCore import QObject, QThread, Signal

from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.jobs.model import Job, JobStatus, Stage, StageState
from mis.jobs.pipeline import EngineFactory, Pipeline
from mis.jobs.store import JobStore
from mis.subtitles.model import Segment

log = logging.getLogger(__name__)


class _QtReporter:
    def __init__(self, q: "JobQueue") -> None:
        self.q = q

    def stage(self, job: Job, stage: Stage, state: StageState, message: str = "") -> None:
        self.q.job_changed.emit(job.id)

    def progress(self, job: Job, fraction: float | None, text: str) -> None:
        self.q.progress.emit(job.id, -1.0 if fraction is None else float(fraction), text)

    def log(self, job: Job, message: str) -> None:
        self.q.log.emit(job.id, message)

    def segment(self, job: Job, segment: Segment) -> None:
        self.q.segment.emit(job.id, segment.start, segment.end, segment.text)


class _Worker(QThread):
    def __init__(self, q: "JobQueue") -> None:
        super().__init__()
        self.q = q

    def run(self) -> None:
        while True:
            job_id = self.q._next()
            if job_id is None:
                return
            self.q._run_one(job_id)


class JobQueue(QObject):
    job_changed = Signal(str)
    progress = Signal(str, float, str)  # fracción -1 = indeterminado
    log = Signal(str, str)
    segment = Signal(str, float, float, str)
    started = Signal(str)
    finished = Signal(str, bool)
    queue_changed = Signal()

    def __init__(self, store: JobStore, settings_provider, engines_factory=None) -> None:
        super().__init__()
        self.store = store
        self.settings_provider = settings_provider  # callable -> Settings
        self.engines_factory = engines_factory or (lambda s: EngineFactory(s))
        self._pending: collections.deque[str] = collections.deque()
        self._cond = threading.Condition()
        self._current: str | None = None
        self._cancel: CancelToken | None = None
        self._stopping = False
        self._worker = _Worker(self)
        self._worker.start()

    # --- API pública -----------------------------------------------------
    def enqueue(self, job_id: str) -> None:
        with self._cond:
            if job_id == self._current or job_id in self._pending:
                return
            job = self.store.load(job_id)
            job.status = JobStatus.QUEUED.value
            job.error = {}
            job.queued_at = time.time()
            job.save()
            self._pending.append(job_id)
            self._cond.notify()
        self.job_changed.emit(job_id)
        self.queue_changed.emit()

    def cancel(self, job_id: str) -> None:
        with self._cond:
            if job_id in self._pending:
                self._pending.remove(job_id)
                job = self.store.load(job_id)
                job.status = JobStatus.CANCELLED.value
                job.save()
                removed = True
            else:
                removed = False
                if job_id == self._current and self._cancel:
                    self._cancel.cancel()
        if removed:
            self.job_changed.emit(job_id)
            self.queue_changed.emit()

    def is_active(self, job_id: str) -> bool:
        with self._cond:
            return job_id == self._current or job_id in self._pending

    @property
    def current(self) -> str | None:
        return self._current

    def pending(self) -> list[str]:
        with self._cond:
            return list(self._pending)

    def busy(self) -> bool:
        with self._cond:
            return self._current is not None or bool(self._pending)

    def shutdown(self, timeout_ms: int = 15000) -> None:
        with self._cond:
            self._stopping = True
            pending = list(self._pending)
            self._pending.clear()
            if self._cancel:
                self._cancel.cancel()
            self._cond.notify_all()
        # Los pendientes conservan el estado «En cola» para reanudarse al abrir.
        del pending
        self._worker.wait(timeout_ms)

    def _mark_failed(self, job_id: str, exc: Exception) -> None:
        """Último recurso: que un trabajo nunca se quede «en curso» tras terminar."""
        try:
            job = self.store.load(job_id)
            if job.status == JobStatus.RUNNING.value:
                job.status = JobStatus.ERROR.value
                job.error = {
                    "message": "El trabajo se detuvo por un error inesperado.",
                    "hint": "Pulsa «Reintentar»: las etapas completadas se reutilizarán. "
                    "Si se repite, revisa la pestaña Registro.",
                    "detail": f"{type(exc).__name__}: {exc}",
                    "stage": job.current_stage,
                }
                job.save()
        except Exception:
            log.exception("No se pudo marcar el trabajo %s como fallido", job_id)

    # --- Hilo de trabajo -------------------------------------------------
    def _next(self) -> str | None:
        from mis.core import pause

        with self._cond:
            while (not self._pending or pause.is_paused()) and not self._stopping:
                self._cond.wait(0.5)  # en pausa no se empieza el siguiente trabajo
            if self._stopping:
                return None
            self._current = self._pending.popleft()
            self._cancel = CancelToken()
            return self._current

    def _run_one(self, job_id: str) -> None:
        ok = False
        self.started.emit(job_id)
        self.queue_changed.emit()
        try:
            job = self.store.load(job_id)
            settings: Settings = self.settings_provider()
            pipeline = Pipeline(job, settings, _QtReporter(self), self._cancel, self.engines_factory(settings))
            ok = pipeline.run()
        except Exception as exc:
            log.exception("Fallo no controlado en el trabajo %s", job_id)
            self._mark_failed(job_id, exc)
        finally:
            if self._stopping:
                # Se cerró la aplicación: el trabajo queda marcado para reanudarse.
                try:
                    job = self.store.load(job_id)
                    if job.status in (JobStatus.CANCELLED.value, JobStatus.RUNNING.value):
                        job.status = JobStatus.QUEUED.value
                        job.save()
                except Exception:
                    log.exception("No se pudo marcar %s para reanudar", job_id)
            with self._cond:
                self._current = None
                self._cancel = None
            self.job_changed.emit(job_id)
            self.finished.emit(job_id, ok)
            self.queue_changed.emit()
