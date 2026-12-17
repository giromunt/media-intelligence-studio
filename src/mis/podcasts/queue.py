"""Cola de indexado de episodios en un hilo propio (la interfaz nunca se bloquea).

Procesa un episodio cada vez, del más reciente al más antiguo según se encolan.
Si la cola de vídeos está trabajando, espera: dos transcripciones a la vez en la
CPU serían más lentas que una detrás de otra.
"""

from __future__ import annotations

import collections
import logging
import threading
import time
import traceback

from PySide6.QtCore import QObject, QThread, Signal

from mis.core import pause
from mis.core.cancel import CancelledError, CancelToken
from mis.core.errors import MISError
from mis.i18n import tr
from mis.podcasts import indexer
from mis.podcasts.library import ERROR, INDEXED, NEW, QUEUED, Library

log = logging.getLogger(__name__)


def vocabulary(pod, ep) -> str:
    """Nombres del canal y del episodio para que Whisper los escriba bien (p. ej. los presentadores)."""
    parts = [pod.title, pod.author] if pod else []
    parts.append(ep.title)
    return ", ".join(p for p in parts if p)


class _StopFlag:
    """Para que la espera de la pausa termine al cerrar la aplicación."""

    def __init__(self, q: "PodcastQueue") -> None:
        self.q = q

    @property
    def cancelled(self) -> bool:
        return self.q._stopping


class _Thread(QThread):
    def __init__(self, owner: "PodcastQueue") -> None:
        super().__init__()
        self.owner = owner

    def run(self) -> None:
        self.owner._loop()


class PodcastQueue(QObject):
    progress = Signal(int, float, str)  # episodio, fracción (-1 = indeterminado), texto
    changed = Signal(int)  # episodio cuyo estado ha cambiado
    idle = Signal()

    def __init__(self, library: Library, settings_provider, other_busy=lambda: False) -> None:
        super().__init__()
        self.lib = library
        self.settings_provider = settings_provider
        self.other_busy = other_busy
        self._pending: collections.deque[int] = collections.deque()
        self._cond = threading.Condition()
        self._current: int | None = None
        self._cancel: CancelToken | None = None
        self._stopping = False
        self._thread = _Thread(self)
        self._thread.start()

    # --- API --------------------------------------------------------------
    def enqueue(self, ids: list[int]) -> int:
        added = 0
        with self._cond:
            for eid in ids:
                if eid == self._current or eid in self._pending:
                    continue
                self.lib.set_status(eid, QUEUED)
                self._pending.append(eid)
                added += 1
            self._cond.notify()
        for eid in ids:
            self.changed.emit(eid)
        return added

    def cancel(self, ids: list[int] | None = None) -> None:
        """Quita de la cola (``None`` = todos) y detiene el episodio en curso si está incluido."""
        removed: list[int] = []
        with self._cond:
            for eid in list(self._pending):
                if ids is None or eid in ids:
                    self._pending.remove(eid)
                    removed.append(eid)
            if self._current is not None and (ids is None or self._current in ids) and self._cancel:
                self._cancel.cancel()
        for eid in removed:
            self._restore(eid)
            self.changed.emit(eid)

    @property
    def current(self) -> int | None:
        return self._current

    def busy(self) -> bool:
        with self._cond:
            return self._current is not None or bool(self._pending)

    def pending(self) -> list[int]:
        with self._cond:
            return list(self._pending)

    def shutdown(self, timeout_ms: int = 15000) -> None:
        with self._cond:
            self._stopping = True
            self._pending.clear()  # conservan el estado «en cola» y se reanudan al abrir
            if self._cancel:
                self._cancel.cancel()
            self._cond.notify_all()
        self._thread.wait(timeout_ms)

    # --- hilo -------------------------------------------------------------
    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
            pause.wait_if_paused(_StopFlag(self))
            waited = False
            while self.other_busy() and not self._stopping:
                if not waited:
                    self.progress.emit(self._pending[0] if self._pending else -1, -1.0,
                                       tr("Esperando a que termine la cola de vídeos"))
                    waited = True
                time.sleep(2)
            with self._cond:
                if self._stopping or not self._pending:
                    continue
                eid = self._pending.popleft()
                self._current = eid
                self._cancel = CancelToken()
                cancel = self._cancel
            self.changed.emit(eid)
            try:
                self._process(eid, cancel)
            finally:
                with self._cond:
                    self._current = None
                    self._cancel = None
                    empty = not self._pending
                self.changed.emit(eid)
                if empty:
                    self.idle.emit()

    def _process(self, eid: int, cancel: CancelToken) -> None:
        ep = self.lib.episode(eid)
        if ep is None:
            return
        pod = self.lib.podcast(ep.podcast_id)
        settings = self.settings_provider()

        def prog(frac, msg):
            self.progress.emit(eid, -1.0 if frac is None else float(frac), str(msg or ""))

        try:
            n = indexer.index_episode(self.lib, settings, ep, language=pod.language if pod else "",
                                      cancel=cancel, progress=prog, vocabulary=vocabulary(pod, ep))
            log.info("Episodio %s indexado: %s fragmentos", eid, n)
        except CancelledError:
            # cancelado por el usuario o al cerrar: al cerrar se queda «en cola» para reanudarse
            if self._stopping:
                self.lib.set_status(eid, QUEUED)
            else:
                self._restore(eid)
        except MISError as exc:
            log.warning("Episodio %s: %s %s", eid, exc.message, exc.detail[-2000:])
            self._restore(eid, (exc.message + (" " + exc.hint if exc.hint else "")).strip())
        except Exception as exc:  # noqa: BLE001 - nunca dejar un episodio «en curso»
            log.error("Episodio %s: error inesperado\n%s", eid, traceback.format_exc())
            self._restore(eid, tr("Error inesperado: {v}", v=type(exc).__name__))

    def _restore(self, eid: int, error: str = "") -> None:
        """Tras cancelar o fallar: un episodio ya transcrito sigue indexado (solo faltaba completar algo)."""
        ep = self.lib.episode(eid)
        if ep is not None and self.lib.transcript(eid):
            self.lib.set_status(eid, INDEXED, error)
        else:
            self.lib.set_status(eid, ERROR if error else NEW, error)


__all__ = ["PodcastQueue"]
