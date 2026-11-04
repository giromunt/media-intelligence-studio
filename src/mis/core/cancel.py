from __future__ import annotations

import threading

from mis.core.errors import CancelledError


class CancelToken:
    """Señal de cancelación compartida entre la interfaz y los trabajos."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise CancelledError()

    def wait(self, timeout: float) -> bool:
        return self._event.wait(timeout)
