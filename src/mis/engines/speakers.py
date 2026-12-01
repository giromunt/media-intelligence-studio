"""Identificación de hablantes («quién habla») en local con sherpa-onnx.

Dos modelos ONNX pequeños (≈34 MB en total) que se descargan **solo cuando el
usuario lo pide** desde github.com/k2-fsa/sherpa-onnx: segmentación pyannote 3.0
(MIT) e identificación de voz WeSpeaker ResNet34 entrenado con VoxCeleb
(Apache-2.0). Se verifican con SHA-256. El audio nunca sale del equipo.

Los turnos se guardan en ``work/speakers.json`` junto con los nombres que pone
el usuario y los cambios manuales por segmento; la transcripción no se toca.
"""

from __future__ import annotations
from mis.i18n import tr

import json
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from mis.core import paths
from mis.core.cancel import CancelToken
from mis.core.config import Settings, atomic_write_text, read_text_with_retry, replace_with_retry
from mis.core.download import download, sha256_file
from mis.core.errors import CancelledError, DependencyError, MISError
from mis.core.process import child_env, run_process
from mis.engines import tools
from mis.subtitles.model import Segment

SOURCE_HOST = "github.com (k2-fsa/sherpa-onnx)"
DOWNLOAD_MB = 34

SEGMENTATION = {
    "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/"
           "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "sha256": "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",
    "member": "sherpa-onnx-pyannote-segmentation-3-0/model.int8.onnx",
    "member_sha256": "d582f4b4c6b48205de7e0643c57df0df5615a3c176189be3fc461e9d18827b5d",
    "file": "segmentation-pyannote-3.0.int8.onnx",
}
EMBEDDING = {
    "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
           "wespeaker_en_voxceleb_resnet34_LM.onnx",
    "sha256": "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012",
    "file": "embedding-wespeaker-voxceleb-resnet34.onnx",
}
MODEL_VERSION = "pyannote3-int8+wespeaker-resnet34"


def package_available() -> bool:
    import importlib.util

    if tools.is_frozen():
        return True  # incluido en mis-worker.exe
    return importlib.util.find_spec("sherpa_onnx") is not None


def models_dir() -> Path:
    return paths.data_dir() / "models" / "speakers"


def segmentation_path() -> Path:
    return models_dir() / SEGMENTATION["file"]


def embedding_path() -> Path:
    return models_dir() / EMBEDDING["file"]


def models_ready() -> bool:
    return segmentation_path().is_file() and embedding_path().is_file()


def download_models(cancel: CancelToken | None = None,
                    progress: Callable[[float | None, str], None] | None = None) -> None:
    """Descarga y verifica los dos modelos (operación externa, solo bajo petición)."""
    d = models_dir()
    d.mkdir(parents=True, exist_ok=True)
    if not segmentation_path().is_file():
        archive = d / "segmentation.tar.bz2"
        download(SEGMENTATION["url"], archive, SEGMENTATION["sha256"], cancel, progress, "modelo de segmentación")
        try:
            with tarfile.open(archive, "r:bz2") as tar:
                member = tar.getmember(SEGMENTATION["member"])  # solo ese archivo; nunca se extrae el resto
                src = tar.extractfile(member)
                if src is None:
                    raise MISError(tr("El paquete del modelo de segmentación está incompleto."))
                tmp = segmentation_path().with_suffix(".part")
                with open(tmp, "wb") as fh:
                    fh.write(src.read())
            if sha256_file(tmp) != SEGMENTATION["member_sha256"]:
                tmp.unlink(missing_ok=True)
                raise MISError(tr("El modelo de segmentación descargado no es el esperado."))
            replace_with_retry(tmp, segmentation_path())
        except (tarfile.TarError, KeyError, EOFError, OSError) as exc:
            raise MISError(tr("No se ha podido abrir el modelo de segmentación descargado."), detail=str(exc)) from exc
        finally:
            archive.unlink(missing_ok=True)
    if not embedding_path().is_file():
        download(EMBEDDING["url"], embedding_path(), EMBEDDING["sha256"], cancel, progress, "modelo de voces")


# ---------------------------------------------------------------------------
# Turnos y asignación a segmentos
# ---------------------------------------------------------------------------


@dataclass
class Turn:
    start: float
    end: float
    speaker: str  # "S1", "S2"… por orden de aparición


def normalize_turns(raw: list[dict]) -> list[Turn]:
    order: dict[int, str] = {}
    out = []
    for t in sorted(raw, key=lambda x: x["start"]):
        sid = order.setdefault(int(t["speaker"]), f"S{len(order) + 1}")
        out.append(Turn(float(t["start"]), float(t["end"]), sid))
    return out


def assign(segments: list[Segment], turns: list[Turn]) -> list[str | None]:
    """Hablante de cada segmento: el de mayor solapamiento; si no hay, el turno más cercano (< 1 s)."""
    out: list[str | None] = []
    for seg in segments:
        best, best_ov = None, 0.0
        for t in turns:
            if t.end <= seg.start or t.start >= seg.end:
                continue
            ov = min(t.end, seg.end) - max(t.start, seg.start)
            if ov > best_ov:
                best, best_ov = t.speaker, ov
        if best is None and turns:
            mid = (seg.start + seg.end) / 2
            near = min(turns, key=lambda t: min(abs(t.start - mid), abs(t.end - mid)))
            if min(abs(near.start - mid), abs(near.end - mid)) < 1.0:
                best = near.speaker
        out.append(best)
    return out


def default_name(sid: str) -> str:
    return f"Hablante {sid[1:]}" if sid.startswith("S") else sid


@dataclass
class SpeakerData:
    key: str = ""
    turns: list[Turn] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # S1 -> «Ana»
    overrides: dict[str, str] = field(default_factory=dict)  # inicio del segmento (ms) -> S2

    @staticmethod
    def path(work_dir: Path) -> Path:
        return work_dir / "speakers.json"

    @classmethod
    def load(cls, work_dir: Path) -> "SpeakerData | None":
        p = cls.path(work_dir)
        if not p.exists():
            return None
        d = json.loads(read_text_with_retry(p))
        return cls(d.get("key", ""), [Turn(**t) for t in d.get("turns", [])], dict(d.get("names", {})),
                   dict(d.get("overrides", {})))

    def save(self, work_dir: Path) -> None:
        atomic_write_text(self.path(work_dir), json.dumps({
            "key": self.key, "model": MODEL_VERSION,
            "turns": [t.__dict__ for t in self.turns], "names": self.names, "overrides": self.overrides,
        }, ensure_ascii=False, indent=1))

    def speaker_ids(self) -> list[str]:
        ids = []
        for t in self.turns:
            if t.speaker not in ids:
                ids.append(t.speaker)
        for v in self.overrides.values():
            if v not in ids:
                ids.append(v)
        return ids

    def name(self, sid: str | None) -> str | None:
        if not sid:
            return None
        return (self.names.get(sid) or "").strip() or default_name(sid)

    def ids_for(self, segments: list[Segment]) -> list[str | None]:
        ids = assign(segments, self.turns)
        for i, seg in enumerate(segments):
            o = self.overrides.get(str(int(round(seg.start * 1000))))
            if o:
                ids[i] = o
        return ids

    def labels(self, segments: list[Segment]) -> list[str | None]:
        return [self.name(i) for i in self.ids_for(segments)]

    def set_override(self, seg: Segment, sid: str | None) -> None:
        k = str(int(round(seg.start * 1000)))
        if sid:
            self.overrides[k] = sid
        else:
            self.overrides.pop(k, None)


def labels_for_job(work_dir: Path, segments: list[Segment]) -> list[str | None] | None:
    data = SpeakerData.load(work_dir)
    return data.labels(segments) if data else None


# ---------------------------------------------------------------------------
# Ejecución
# ---------------------------------------------------------------------------


def diarize(settings: Settings, wav: Path, out_json: Path, num_speakers: int = 0,
            cancel: CancelToken | None = None, progress: Callable[[float | None, str], None] | None = None,
            log: Callable[[str], None] | None = None) -> list[Turn]:
    if not package_available() and not tools.is_frozen():
        raise DependencyError(tr("Falta el componente de identificación de hablantes (sherpa-onnx)."),
                              hint=tools.repair_hint())
    if not models_ready():
        raise DependencyError(
            tr("Faltan los modelos de identificación de hablantes."),
            hint=tr("Descárgalos en Ajustes › Hablantes (unos {DOWNLOAD_MB} MB desde {SOURCE_HOST}).", DOWNLOAD_MB = DOWNLOAD_MB, SOURCE_HOST = SOURCE_HOST),
        )
    args = tools.app_worker_command("diarize") + [
        "--audio", str(wav), "--segmentation", str(segmentation_path()), "--embedding", str(embedding_path()),
        "--output", str(out_json), "--num-speakers", str(int(num_speakers)),
        "--threshold", str(settings.speaker_threshold),
    ]
    error: dict = {}

    def handle(line: str) -> None:
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if ev.get("type") == "progress" and progress:
            progress(float(ev["fraction"]), tr("Identificando hablantes"))
        elif ev.get("type") == "error":
            error.update(ev)
        elif ev.get("type") == "done" and log:
            log(tr("Hablantes: {v} voces distintas en {v2} turnos.", v = ev.get('speakers'), v2 = ev.get('turns')))

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.unlink(missing_ok=True)
    res = run_process(args, on_stdout=handle, on_stderr=None, cancel=cancel, env=child_env(), tail=40,
                      tool_name="hablantes")
    if cancel is not None and cancel.cancelled:
        raise CancelledError()
    if error.get("code") == "memory":
        raise MISError(tr("No hay memoria suficiente para identificar hablantes."),
                       hint=tr("Cierra otros programas o recorta el vídeo."))
    if not res.ok or not out_json.exists():
        raise MISError(tr("No se han podido identificar los hablantes."),
                       hint=tr("Consulta el registro del trabajo."), detail=error.get("message") or res.stderr_text())
    return normalize_turns(json.loads(out_json.read_text(encoding="utf-8"))["turns"])
