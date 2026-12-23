"""Detección de cambios de diapositiva o escena y selección de capturas.

Método (CPU, sin modelos):

1. FFmpeg decodifica el vídeo a 1 fotograma cada ``interval`` segundos, reducido
   a 160×90 en escala de grises, y lo envía por una tubería (sin archivos).
2. Se mide la diferencia media entre fotogramas consecutivos y respecto al
   inicio del tramo actual (para captar transiciones lentas o animaciones).
3. Un tramo estable de al menos ``min_stable`` segundos es una candidata; su
   representante es el **último** fotograma del tramo, cuando la diapositiva ya
   ha terminado de construirse (viñetas que aparecen una a una).
4. Se descartan fotogramas vacíos (negro, blanco) y duplicados mediante un hash
   perceptual (dHash): una diapositiva que vuelve a aparecer no se repite.
5. Las capturas elegidas se extraen a resolución completa en JPEG.
"""

from __future__ import annotations
from mis.i18n import tr

import json
import logging
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from mis.core.cancel import CancelToken
from mis.core.config import atomic_write_text, read_text_with_retry
from mis.core.errors import CancelledError, MISError
from mis.core.process import child_env, kill_tree, popen_kwargs, read_rest, run_quick
from mis.engines.ffmpeg import FFmpegTools

log = logging.getLogger(__name__)

W, H = 160, 90
FRAME_BYTES = W * H

ProgressCb = Callable[[float | None, str], None]


@dataclass
class DetectParams:
    sensitivity: float = 0.5  # 0 = solo cambios grandes, 1 = cualquier cambio
    interval: float = 1.0  # segundos entre muestras
    min_stable: float = 2.0  # duración mínima de un tramo para ser candidata
    max_captures: int = 60
    dedupe_distance: int = 6  # bits distintos del dHash para considerar duplicado

    def threshold(self) -> float:
        s = min(1.0, max(0.0, self.sensitivity))
        return 0.12 - 0.10 * s  # 0,12 (poco sensible) … 0,02 (muy sensible)


@dataclass
class Capture:
    id: str
    t: float  # instante de la captura (segundos)
    start: float  # tramo en el que la imagen permanece estable
    end: float
    file: str = ""  # nombre del JPEG dentro de la carpeta de capturas
    dhash: str = ""
    repeats: list[float] = field(default_factory=list)  # otras apariciones de la misma imagen
    manual: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> "Capture":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def capture_id(t: float, manual: bool = False) -> str:
    return f"{'m' if manual else 'c'}{int(round(t * 1000)):09d}"


# ---------------------------------------------------------------------------
# Muestreo
# ---------------------------------------------------------------------------


def sample_frames(
    t: FFmpegTools,
    media: Path,
    duration: float,
    interval: float,
    cancel: CancelToken | None = None,
    progress: ProgressCb | None = None,
):
    """Generador de (segundos, fotograma uint8 H×W)."""
    args = [
        str(t.ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(media), "-an", "-sn",
        "-vf", f"fps=1/{interval:g},scale={W}:{H}:flags=area,format=gray",
        "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
    ]
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=child_env(), **popen_kwargs())
    i = 0
    try:
        assert proc.stdout is not None
        while True:
            if cancel is not None and cancel.cancelled:
                kill_tree(proc)
                raise CancelledError()
            buf = proc.stdout.read(FRAME_BYTES)
            if not buf or len(buf) < FRAME_BYTES:
                break
            ts = i * interval
            if progress and duration > 0 and i % 5 == 0:
                progress(min(1.0, ts / duration), tr("Buscando cambios de imagen"))
            yield ts, np.frombuffer(buf, dtype=np.uint8).reshape(H, W)
            i += 1
    finally:
        if proc.poll() is None:
            kill_tree(proc)
        err = read_rest(proc.stderr).decode("utf-8", "replace")
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            log.warning("ffmpeg no termina tras cancelar: %s", proc.pid)
        if i == 0 and proc.returncode not in (0, None) and not (cancel and cancel.cancelled):
            raise MISError(tr("No se ha podido leer la imagen del vídeo."), detail=err[-3000:])


# ---------------------------------------------------------------------------
# Análisis
# ---------------------------------------------------------------------------


def dhash(frame: np.ndarray) -> int:
    """Hash perceptual de 64 bits (diferencias horizontales sobre 9×8)."""
    h, w = frame.shape
    ys = np.linspace(0, h, 9, dtype=int)
    xs = np.linspace(0, w, 10, dtype=int)
    small = np.array([[frame[ys[r]:ys[r + 1], xs[c]:xs[c + 1]].mean() for c in range(9)] for r in range(8)])
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean()) / 255.0


def _blank(frame: np.ndarray) -> bool:
    return float(frame.std()) < 4.0


@dataclass
class _Segment:
    start: float
    last_t: float
    first: np.ndarray
    last: np.ndarray


def find_candidates(frames, params: DetectParams) -> list[Capture]:
    """Tramos estables a partir de los fotogramas muestreados (sin extraer imágenes)."""
    thr = params.threshold()
    segments: list[_Segment] = []
    cur: _Segment | None = None
    prev = None
    for ts, f in frames:
        if cur is None:
            cur = _Segment(ts, ts, f, f)
        else:
            if _diff(prev, f) > thr or _diff(cur.first, f) > thr * 1.6:
                segments.append(cur)
                cur = _Segment(ts, ts, f, f)
            else:
                cur.last_t, cur.last = ts, f
        prev = f
    if cur is not None:
        segments.append(cur)

    out: list[Capture] = []
    kept: list[tuple[int, Capture, np.ndarray]] = []
    for seg in segments:
        span = seg.last_t - seg.start + params.interval
        if span < params.min_stable or _blank(seg.last):
            continue
        h = dhash(seg.last)
        dup = next((c for hh, c, _f in kept if hamming(hh, h) <= params.dedupe_distance), None)
        if dup is not None:
            dup.repeats.append(round(seg.start, 2))
            continue
        if kept:
            # Construcción progresiva de la misma diapositiva: se conserva la versión más completa.
            ph, pc, pf = kept[-1]
            if hamming(ph, h) <= params.dedupe_distance * 2 and _diff(pf, seg.last) < thr * 2:
                pc.t, pc.end, pc.dhash = round(seg.last_t, 2), round(seg.last_t + params.interval, 2), f"{h:016x}"
                kept[-1] = (h, pc, seg.last)
                continue
        cap = Capture(capture_id(seg.last_t), round(seg.last_t, 2), round(seg.start, 2),
                      round(seg.last_t + params.interval, 2), dhash=f"{h:016x}")
        kept.append((h, cap, seg.last))
        out.append(cap)
    for c in out:
        c.id = capture_id(c.t)
    if len(out) > params.max_captures:
        # Se priorizan las imágenes que permanecen más tiempo en pantalla.
        longest = sorted(out, key=lambda c: c.end - c.start, reverse=True)[: params.max_captures]
        out = sorted(longest, key=lambda c: c.t)
    return out


# ---------------------------------------------------------------------------
# Extracción
# ---------------------------------------------------------------------------


def extract_frame(t: FFmpegTools, media: Path, at: float, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    res = run_quick(
        [t.ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", f"{max(0.0, at):.3f}", "-i", media,
         "-frames:v", "1", "-q:v", "2", dest],
        timeout=120,
    )
    if not res.ok or not dest.exists():
        raise MISError(tr("No se ha podido extraer la captura."), detail=res.stderr_text())
    return dest


def add_manual(t: FFmpegTools, media: Path, at: float, folder: Path) -> Capture:
    """Añade a la selección el fotograma del instante ``at`` (segundos del medio de trabajo)."""
    cid = capture_id(at, manual=True)
    cs = CaptureSet.load(folder)
    existing = cs.by_id(cid)
    if existing is not None:
        if cid in cs.excluded:
            cs.excluded.remove(cid)
            cs.save_selection(folder)
        return existing
    file = f"{cid}.jpg"
    extract_frame(t, media, at, folder / file)
    cap = Capture(cid, round(at, 3), round(at, 3), round(at, 3), file=file, manual=True)
    cs.captures.append(cap)
    cs.captures.sort(key=lambda c: c.t)
    cs.save_selection(folder)
    return cap


def remove_manual(folder: Path, cid: str) -> None:
    cs = CaptureSet.load(folder)
    cap = cs.by_id(cid)
    if cap is None or not cap.manual:
        return
    cs.captures.remove(cap)
    cs.save_selection(folder)
    (folder / cap.file).unlink(missing_ok=True)


def detect(
    t: FFmpegTools,
    media: Path,
    duration: float,
    out_dir: Path,
    params: DetectParams,
    cancel: CancelToken | None = None,
    progress: ProgressCb | None = None,
) -> list[Capture]:
    out_dir.mkdir(parents=True, exist_ok=True)
    caps = find_candidates(sample_frames(t, media, duration, params.interval, cancel, progress), params)
    for n, cap in enumerate(caps, 1):
        if cancel is not None:
            cancel.raise_if_cancelled()
        cap.file = f"{cap.id}.jpg"
        extract_frame(t, media, cap.t, out_dir / cap.file)
        if progress:
            progress(n / max(1, len(caps)), tr("Extrayendo capturas · {n} de {v}", n = n, v = len(caps)))
    return caps


# ---------------------------------------------------------------------------
# Persistencia: capturas detectadas + selección del usuario
# ---------------------------------------------------------------------------


@dataclass
class CaptureSet:
    captures: list[Capture]
    params: dict = field(default_factory=dict)
    excluded: list[str] = field(default_factory=list)  # deseleccionadas por el usuario
    included: list[str] = field(default_factory=list)  # forzadas aunque el análisis las vea irrelevantes

    @classmethod
    def load(cls, folder: Path) -> "CaptureSet":
        data, sel = {}, {}
        if (folder / "captures.json").exists():
            data = json.loads(read_text_with_retry(folder / "captures.json"))
        if (folder / "selection.json").exists():
            sel = json.loads(read_text_with_retry(folder / "selection.json"))
        caps = [Capture.from_dict(c) for c in data.get("captures", [])]
        caps += [Capture.from_dict(c) for c in sel.get("manual", [])]
        caps.sort(key=lambda c: c.t)
        return cls(caps, data.get("params", {}), list(sel.get("excluded", [])), list(sel.get("included", [])))

    def save_detected(self, folder: Path) -> None:
        auto = [asdict(c) for c in self.captures if not c.manual]
        atomic_write_text(folder / "captures.json",
                          json.dumps({"params": self.params, "captures": auto}, ensure_ascii=False, indent=1))

    def save_selection(self, folder: Path) -> None:
        manual = [asdict(c) for c in self.captures if c.manual]
        ids = {c.id for c in self.captures}
        atomic_write_text(folder / "selection.json", json.dumps({
            "excluded": [i for i in self.excluded if i in ids],
            "included": [i for i in self.included if i in ids],
            "manual": manual,
        }, ensure_ascii=False, indent=1))

    def is_selected(self, cap: Capture, relevant: bool | None = True) -> bool:
        if cap.id in self.excluded:
            return False
        if cap.id in self.included or cap.manual:
            return True
        return relevant is not False

    def by_id(self, cid: str) -> Capture | None:
        return next((c for c in self.captures if c.id == cid), None)
