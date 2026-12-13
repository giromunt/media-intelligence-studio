"""Detección de risas en el audio con YAMNet (AudioSet) en local.

El modelo va dentro de la aplicación (``mis/assets/yamnet``): lo convierte la CI desde
el original de Google (Apache 2.0), así que no se descarga nada en el PC.

``detect`` ejecuta el worker sobre el WAV de 16 kHz que ya se ha preparado para
Whisper y devuelve, para cada marco de 0,48 s, la probabilidad de risa. ``analyze``
lo convierte en una curva por minutos y en los momentos con más risas.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis.core.cancel import CancelledError, CancelToken
from mis.core.errors import MISError
from mis.core.process import child_env, run_process
from mis.engines import tools
from mis.i18n import tr

MODEL_VERSION = "yamnet-2"


def model_dir() -> Path:
    env = os.environ.get("MIS_YAMNET_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "assets" / "yamnet"


def available() -> bool:
    d = model_dir()
    return (d / "yamnet.onnx").is_file() and (d / "yamnet_class_map.csv").is_file()


def detect(wav: Path, out_json: Path, cancel: CancelToken | None = None,
           progress: Callable[[float | None, str], None] | None = None) -> dict:
    if not available():
        raise MISError(tr("Falta el modelo de detección de risas."), hint=tools.repair_hint())
    d = model_dir()
    args = tools.app_worker_command("laughs") + [
        "--audio", str(wav), "--model", str(d / "yamnet.onnx"), "--classes", str(d / "yamnet_class_map.csv"),
        "--output", str(out_json)]
    error: dict = {}

    def handle(line: str) -> None:
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if ev.get("type") == "progress" and progress:
            progress(float(ev["fraction"]), tr("Buscando las risas"))
        elif ev.get("type") == "error":
            error.update(ev)

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.unlink(missing_ok=True)
    res = run_process(args, on_stdout=handle, on_stderr=None, cancel=cancel, env=child_env(), tail=40,
                      tool_name="risas")
    if cancel is not None and cancel.cancelled:
        raise CancelledError()
    if not res.ok or not out_json.exists():
        raise MISError(tr("No se han podido detectar las risas."), detail=error.get("message") or res.stderr_text())
    return json.loads(out_json.read_text(encoding="utf-8"))


@dataclass
class Moment:
    start: float
    end: float
    score: float  # 0..1, intensidad media de la risa en el momento

    def to_dict(self) -> dict:
        return {"start": round(self.start, 2), "end": round(self.end, 2), "score": round(self.score, 3)}


# Calibración (CI, packaging/laugh_calibrate.py, risas reales de ESC-50): la voz sola
# nunca pasa de ~0,01, una risa sola da 0,15–0,9 y una risa por debajo de alguien que
# habla, 0,02–0,13. Por eso cuenta todo lo que supera FLOOR y los momentos se ordenan
# por la suma de risa en una ventana, no por la media (que se diluía con la voz).
FLOOR = 0.02
MIN_PEAK = 0.12  # suma mínima en la ventana para considerarlo un momento de risa


def analyze(data: dict, top: int = 8, window_s: float = 6.0, min_gap_s: float = 90.0,
            bin_s: float = 60.0) -> dict:
    """Curva de risas por minuto y los ``top`` momentos con más risas (separados ``min_gap_s``)."""
    hop = float(data.get("hop") or 0.48)
    laugh = [float(x) for x in data.get("laugh") or []]
    music = [float(x) for x in data.get("music") or []] + [0.0] * len(laugh)
    # La música (sintonía, cortinillas) no cuenta como risa aunque el modelo dude
    laugh = [lv if not (music[i] > 0.5 and music[i] > lv) else 0.0 for i, lv in enumerate(laugh)]
    eff = [max(0.0, lv - FLOOR) for lv in laugh]
    n = len(eff)
    per_bin = max(1, int(round(bin_s / hop)))
    curve = [round(sum(eff[i:i + per_bin]), 3) for i in range(0, n, per_bin)]
    w = max(1, int(round(window_s / hop)))
    sums = [0.0] * n
    acc = 0.0
    for i in range(n):  # suma móvil de las últimas w ventanas
        acc += eff[i]
        if i >= w:
            acc -= eff[i - w]
        sums[i] = acc
    gap = int(round(min_gap_s / hop))
    taken: list[Moment] = []
    blocked = [False] * n
    for i in sorted(range(n), key=lambda i: -sums[i]):
        if len(taken) >= top or sums[i] < MIN_PEAK:
            break
        if blocked[i]:
            continue
        start_i = max(0, i - w + 1)
        taken.append(Moment(start_i * hop, i * hop + 0.96, sums[i]))
        for j in range(max(0, i - gap), min(n, i + gap + 1)):
            blocked[j] = True
    best = max((m.score for m in taken), default=1.0) or 1.0
    for m in taken:  # intensidad relativa al momento más fuerte del episodio
        m.score = m.score / best
    taken.sort(key=lambda m: m.start)
    share = sum(1 for v in laugh if v >= 0.05) / n if n else 0.0
    # Marcos con algo de risa, en forma dispersa: permite reanalizar sin volver a descargar
    sparse = [[i, round(v, 3)] for i, v in enumerate(laugh) if v >= 0.01]
    return {"model": MODEL_VERSION, "bin": bin_s, "hop": hop, "frames": n, "curve": curve,
            "moments": [m.to_dict() for m in taken], "share": round(share, 4), "sparse": sparse,
            "max": round(max(laugh, default=0.0), 3)}


def reanalyze(stored: dict) -> dict:
    """Vuelve a calcular la curva y los momentos con los marcos guardados (``sparse``)."""
    n = int(stored.get("frames") or 0)
    laugh = [0.0] * n
    for i, v in stored.get("sparse") or []:
        if 0 <= i < n:
            laugh[i] = float(v)
    return analyze({"hop": stored.get("hop", 0.48), "laugh": laugh})


__all__ = ["available", "detect", "analyze", "reanalyze", "FLOOR", "model_dir", "Moment", "MODEL_VERSION"]
