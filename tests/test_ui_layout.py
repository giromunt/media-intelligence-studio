"""La interfaz debe caber en pantallas pequeñas o con escalado alto (Windows 125–175 %).

Se simulan pantallas con la plataforma «offscreen» de Qt y se comprueba que
ninguna ventana ni diálogo exige más espacio del disponible.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

SCREENS = {
    "1080p al 150 %": (1280, 680),
    "1080p al 175 %": (1097, 590),
    "1366×768 al 100 %": (1366, 728),
}

PROBE = textwrap.dedent(
    """
    import json, os, sys, tempfile
    sys.path[:0] = [sys.argv[1] + "/src", sys.argv[1] + "/tests"]
    tmp = tempfile.mkdtemp(); os.environ["MIS_DATA_DIR"] = tmp + "/data"
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    from mis.ui.theme import apply_theme; apply_theme(app)
    from mis.core.config import Settings
    from mis.jobs.store import JobStore
    from mis.jobs.model import JobOptions, SourceKind
    from mis.jobs.queue import JobQueue
    from mis.ui.main_window import MainWindow
    from mis.ui.new_job_dialog import NewJobDialog
    from mis.ui.settings_dialog import SettingsDialog
    from mis.ui.diagnostics_dialog import DiagnosticsDialog
    from mis.engines import diagnostics as dg
    s = Settings(workspace_dir=tmp + "/ws", tools_search_root=tmp)
    st = JobStore(s.resolved_workspace())
    job = st.create(SourceKind.FILE, tmp + "/Un título de vídeo bastante largo para comprobar el ajuste del texto.mp4",
                    JobOptions(target_languages=["en"]))
    q = JobQueue(st, lambda: s)
    w = MainWindow(s, st, q, run_diagnostics=False, start_module="media"); w.show(); w.reload_jobs(select=job.id); app.processEvents()
    scr = app.primaryScreen().availableGeometry()
    out = {"screen": [scr.width(), scr.height()], "items": {}}
    from PySide6.QtWidgets import QWidget
    def rec(name, wd):
        wd.show(); app.processEvents()
        g = wd.frameGeometry(); m = wd.minimumSizeHint()
        wide = sorted(((c.minimumSizeHint().width(), type(c).__name__ + ":" + c.objectName()
                        + ("/" + c.text()[:30] if hasattr(c, "text") and callable(c.text) else ""))
                       for c in wd.findChildren(QWidget) if c.isVisible()), reverse=True)[:8]
        out["items"][name] = {"size": [g.width(), g.height()], "min": [m.width(), m.height()],
                              "inside": scr.contains(g), "widest": wide}
    rec("main", w)
    d = NewJobDialog(s, ["https://youtu.be/x", tmp + "/a.mp4"], w); rec("new_job", d)
    d.trim.setChecked(True); app.processEvents(); rec("new_job_trim", d)
    rec("settings", SettingsDialog(s, w))
    rec("diagnostics", DiagnosticsDialog(s, w, checks=[dg.Check("x", "Componente", "ok")]))
    q.shutdown()
    print("RESULT" + json.dumps(out))
    """
)


@pytest.mark.parametrize("label", list(SCREENS))
def test_windows_fit_small_screens(tmp_path, label):
    w, h = SCREENS[label]
    cfg = tmp_path / "screen.json"
    cfg.write_text(json.dumps({"synchronousWindowSystemEvents": True, "windowFrameMargins": False,
                               "screens": [{"name": "s", "x": 0, "y": 0, "width": w, "height": h,
                                            "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}))
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE, encoding="utf-8")
    # Ruta relativa: en Windows, «C:» dentro de QT_QPA_PLATFORM se confunde con el separador de opciones.
    env = dict(os.environ, QT_QPA_PLATFORM=f"offscreen:configfile={cfg.name}", QT_AUDIO_BACKEND="alsa")
    res = subprocess.run([sys.executable, str(probe), str(ROOT)], capture_output=True, text=True, env=env,
                         timeout=120, cwd=str(tmp_path))
    line = next((ln for ln in res.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, f"rc={res.returncode} {res.stdout[-1000:]} {res.stderr[-2000:]}"
    data = json.loads(line[len("RESULT"):])
    assert data["screen"] == [w, h]
    for name, info in data["items"].items():
        assert info["inside"], f"{name} se sale de la pantalla {label}: {info}"
        assert info["min"][0] <= w and info["min"][1] <= h, f"{name} exige más que {label}: {info}"


def test_flow_layout_wraps(qtbot):
    from PySide6.QtWidgets import QPushButton

    from mis.ui.layout import flow_row

    row = flow_row(*[QPushButton(f"Botón número {i}") for i in range(6)])
    qtbot.addWidget(row)
    one_line = row.layout().heightForWidth(2000)
    narrow = row.layout().heightForWidth(260)
    assert narrow > one_line * 2  # pasa a varias líneas en lugar de exigir más ancho
    assert row.minimumSizeHint().width() < 260
