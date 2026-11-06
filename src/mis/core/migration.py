"""Primer arranque de la versión instalada: reutilizar una copia portátil anterior.

Hasta la v0.4 la aplicación se usaba desde una carpeta (p. ej.
``D:\\Whisper\\MediaIntelligenceStudio``) con ``data\\`` y ``workspace\\`` dentro.
La versión instalada guarda sus datos en el perfil del usuario; al abrirla por
primera vez se ofrece seguir usando los trabajos y ajustes de esa carpeta.

No se mueve ni se borra nada de la copia anterior: los ajustes se copian, los
trabajos se usan en su sitio (el espacio de trabajo apunta a la carpeta antigua)
y el modelo rápido de Whisper ya descargado se reutiliza sin copiarlo.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from mis.core import paths
from mis.core.config import Settings, load_settings, save_settings


@dataclass
class PreviousInstall:
    app_dir: Path
    settings_file: Path
    workspace: Path
    jobs: int

    @property
    def label(self) -> str:
        return f"{self.app_dir} ({self.jobs} trabajo{'s' if self.jobs != 1 else ''})"


def _count_jobs(workspace: Path) -> int:
    jobs = workspace / "jobs"
    try:
        return sum(1 for d in jobs.iterdir() if (d / "manifest.json").exists()) if jobs.is_dir() else 0
    except OSError:
        return 0


def find_previous_installs(roots: list[Path]) -> list[PreviousInstall]:
    """Copias portátiles (``<carpeta>/data/settings.json``) dentro de ``roots`` (un nivel)."""
    found: list[PreviousInstall] = []
    seen: set[Path] = set()
    for root in roots:
        try:
            candidates = [root, *[d for d in root.iterdir() if d.is_dir()]] if root.is_dir() else []
        except OSError:
            continue
        for app_dir in candidates:
            sf = app_dir / "data" / "settings.json"
            if not sf.is_file() or app_dir.resolve() in seen:
                continue
            seen.add(app_dir.resolve())
            try:
                data = json.loads(sf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            ws = Path(data.get("workspace_dir") or app_dir / "workspace")
            found.append(PreviousInstall(app_dir, sf, ws, _count_jobs(ws)))
    found.sort(key=lambda p: (-p.jobs, str(p.app_dir)))
    return found


def import_previous(prev: PreviousInstall) -> Settings:
    """Copia ajustes y datos pequeños; los trabajos y modelos grandes se usan en su sitio."""
    s = load_settings(prev.settings_file)
    if not s.workspace_dir:
        s.workspace_dir = str(prev.workspace)
    if not s.tools_search_root:
        s.tools_search_root = str(prev.app_dir.parent)
    old_data = prev.app_dir / "data"
    if not s.fw_model_dir and (old_data / "models" / "faster-whisper").is_dir():
        s.fw_model_dir = str(old_data / "models" / "faster-whisper")
    new_data = paths.data_dir()
    for sub in ("dictionaries", "models/speakers"):
        src = old_data / sub
        if src.is_dir():
            dst = new_data / sub
            dst.mkdir(parents=True, exist_ok=True)
            for f in src.iterdir():
                if f.is_file() and not (dst / f.name).exists():
                    shutil.copy2(f, dst / f.name)
    stats = old_data / "stats.json"
    if stats.is_file() and not (new_data / "stats.json").exists():
        shutil.copy2(stats, new_data / "stats.json")
    s.window_geometry = ""  # otra pantalla u otro escalado: que la ventana se recoloque
    save_settings(s)
    return s


def default_roots(settings: Settings) -> list[Path]:
    roots = [settings.search_root()]
    from mis.core.config import guess_tools_root

    g = guess_tools_root()
    if g and g not in roots:
        roots.append(g)
    return roots
