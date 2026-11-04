"""Crea los accesos directos de Windows (Escritorio y menú Inicio).

Lo ejecuta Instalar.bat con el Python del entorno de la aplicación. Usa un
pequeño VBScript temporal (WScript.Shell), disponible en cualquier Windows,
para no requerir PowerShell ni dependencias adicionales.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

NAME = "Media Intelligence Studio"


def main() -> int:
    if not sys.platform.startswith("win"):
        print("Solo es necesario en Windows.")
        return 0
    root = Path(__file__).resolve().parents[1]
    target = root / ".venv" / "Scripts" / "media-intelligence-studio.exe"
    if not target.exists():  # alternativa: pythonw -m mis
        target = root / ".venv" / "Scripts" / "pythonw.exe"
        args = "-m mis"
    else:
        args = ""
    icon = root / "src" / "mis" / "ui" / "assets" / "app.ico"
    desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    onedrive_desktop = Path(os.environ.get("OneDrive", "")) / "Desktop" if os.environ.get("OneDrive") else None
    if onedrive_desktop and onedrive_desktop.is_dir():
        desktop = onedrive_desktop
    start_menu = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    created = []
    for folder in (desktop, start_menu):
        if not folder.is_dir():
            continue
        lnk = folder / f"{NAME}.lnk"
        vbs = "\n".join([
            'Set sh = CreateObject("WScript.Shell")',
            f'Set s = sh.CreateShortcut("{lnk}")',
            f's.TargetPath = "{target}"',
            f's.Arguments = "{args}"',
            f's.WorkingDirectory = "{root}"',
            f's.Description = "{NAME}"',
            f's.IconLocation = "{icon},0"',
            "s.Save",
        ])
        with tempfile.NamedTemporaryFile("w", suffix=".vbs", delete=False, encoding="utf-16") as fh:
            fh.write(vbs)
            path = fh.name
        try:
            subprocess.run(["cscript", "//nologo", path], check=True, capture_output=True)
            created.append(str(lnk))
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"No se pudo crear {lnk}: {exc}")
        finally:
            os.unlink(path)
    for c in created:
        print(f"Acceso directo: {c}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
