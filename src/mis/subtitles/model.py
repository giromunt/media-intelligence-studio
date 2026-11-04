"""Modelo de segmentos con tiempo, independiente del formato."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from mis.core.config import atomic_write_text


@dataclass
class Segment:
    start: float  # segundos
    end: float
    text: str
    flags: list[str] = field(default_factory=list)  # avisos de calidad (p. ej. "cifras")

    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def to_dict(self) -> dict:
        d = asdict(self)
        if not d["flags"]:
            d.pop("flags")
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Segment":
        return cls(float(d["start"]), float(d["end"]), str(d.get("text", "")), list(d.get("flags", [])))


@dataclass
class SubtitleDocument:
    segments: list[Segment]
    language: str | None = None
    meta: dict = field(default_factory=dict)  # motor, modelo, origen, etc.

    def to_dict(self) -> dict:
        return {
            "language": self.language,
            "meta": self.meta,
            "segments": [s.to_dict() for s in self.segments],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SubtitleDocument":
        return cls(
            [Segment.from_dict(s) for s in d.get("segments", [])],
            d.get("language"),
            dict(d.get("meta", {})),
        )

    def save_json(self, path: Path) -> None:
        atomic_write_text(path, json.dumps(self.to_dict(), ensure_ascii=False, indent=1))

    @classmethod
    def load_json(cls, path: Path) -> "SubtitleDocument":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def copy(self) -> "SubtitleDocument":
        return SubtitleDocument.from_dict(json.loads(json.dumps(self.to_dict())))
