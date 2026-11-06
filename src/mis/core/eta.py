"""Tiempo restante estimado de cada etapa y velocidad histórica de Whisper.

- :class:`Eta` estima lo que queda de la etapa en curso a partir de su avance
  real (fracción / tiempo transcurrido), suavizado para que no salte.
- Antes de que haya avance suficiente, la transcripción usa la velocidad
  medida en trabajos anteriores de este equipo (``data/stats.json``).
"""

from __future__ import annotations

import json
import time

from mis.core import paths
from mis.core.config import atomic_write_text

MIN_FRACTION = 0.03
MIN_ELAPSED = 8.0
SMOOTHING = 0.25


class Eta:
    def __init__(self, min_fraction: float = MIN_FRACTION, min_elapsed: float = MIN_ELAPSED) -> None:
        self.min_fraction = min_fraction
        self.min_elapsed = min_elapsed
        self.key: str | None = None
        self.start = 0.0
        self.last_fraction = 0.0
        self.estimate: float | None = None
        self.prior: float | None = None

    def reset(self, key: str | None, prior_total: float | None = None, now: float | None = None) -> None:
        self.key = key
        self.start = time.monotonic() if now is None else now
        self.last_fraction = 0.0
        self.estimate = None
        self.prior = prior_total

    def update(self, key: str | None, fraction: float | None, now: float | None = None,
               prior_total: float | None = None) -> float | None:
        """Segundos restantes estimados, o ``None`` si aún no se puede saber."""
        now = time.monotonic() if now is None else now
        if key != self.key or (fraction is not None and fraction + 0.05 < self.last_fraction):
            self.reset(key, prior_total, now)
        elif prior_total is not None and self.prior is None:
            self.prior = prior_total
        if fraction is None or fraction < 0:
            return None
        self.last_fraction = fraction
        elapsed = now - self.start
        if fraction >= 1.0:
            return 0.0
        if fraction < self.min_fraction or elapsed < self.min_elapsed:
            if self.prior:
                return max(0.0, self.prior - elapsed)
            return None
        raw = elapsed * (1.0 - fraction) / fraction
        if self.estimate is None:
            self.estimate = raw
        else:
            # El estimado anterior ya ha consumido el tiempo transcurrido desde entonces.
            self.estimate = (1 - SMOOTHING) * self.estimate + SMOOTHING * raw
        self.estimate = min(self.estimate, raw * 2 + 30)
        return max(0.0, self.estimate)


def format_remaining(secs: float | None) -> str:
    if secs is None:
        return ""
    if secs < 45:
        return "queda menos de 1 min"
    mins = int(round(secs / 60))
    if mins < 60:
        return f"quedan ~{mins} min"
    return f"quedan ~{mins // 60} h {mins % 60:02d} min"


# ---------------------------------------------------------------------------
# Velocidad histórica de transcripción (segundos de cálculo por segundo de audio)
# ---------------------------------------------------------------------------


def _stats_path():
    return paths.data_dir() / "stats.json"


def _load() -> dict:
    try:
        return json.loads(_stats_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record_transcription(backend: str, model: str, audio_seconds: float, elapsed_s: float) -> None:
    if audio_seconds < 20 or elapsed_s <= 0:
        return  # fragmentos muy cortos: la carga del modelo distorsiona la medida
    data = _load()
    speeds = data.setdefault("whisper", {})
    k = f"{backend}/{model}"
    factor = elapsed_s / audio_seconds
    prev = speeds.get(k)
    speeds[k] = round(factor if prev is None else 0.6 * prev + 0.4 * factor, 4)
    try:
        atomic_write_text(_stats_path(), json.dumps(data, indent=1))
    except OSError:
        pass


def expected_transcription(model: str, audio_seconds: float, backend: str | None = None) -> float | None:
    speeds = _load().get("whisper", {})
    if backend and f"{backend}/{model}" in speeds:
        return speeds[f"{backend}/{model}"] * audio_seconds
    vals = [v for k, v in speeds.items() if k.endswith(f"/{model}")]
    return vals[-1] * audio_seconds if vals else None
