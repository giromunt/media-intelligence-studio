"""CI: el detector de risas de la app funciona con el modelo convertido.

Crea un WAV de 2 min 10 s (ruido y tonos, sin risas), ejecuta el worker y comprueba
el número de marcos, que no hay risas falsas y que el bloque a bloque da lo mismo que
analizar el audio de una vez.

    python packaging/laugh_check.py build/data/yamnet
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "src" / "mis" / "engines" / "worker" / "laugh_worker.py"


def main() -> int:
    model_dir = Path(sys.argv[1])
    rng = np.random.default_rng(1)
    n = 16000 * 130
    t = np.arange(n) / 16000
    audio = 0.05 * rng.standard_normal(n) + 0.2 * np.sin(2 * np.pi * 330 * t) * (np.sin(2 * np.pi * 0.2 * t) > 0)
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "prueba.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm.tobytes())
        out = Path(tmp) / "risas.json"
        res = subprocess.run([sys.executable, "-u", str(WORKER), "--audio", str(wav), "--model",
                              str(model_dir / "yamnet.onnx"), "--classes", str(model_dir / "yamnet_class_map.csv"),
                              "--output", str(out)], capture_output=True, text=True, timeout=600)
        print(res.stdout[-2000:], res.stderr[-2000:])
        if res.returncode != 0:
            return 1
        data = json.loads(out.read_text(encoding="utf-8"))
        expected = 1 + -(-max(0, n - 15360) // 7680)
        print("marcos:", len(data["laugh"]), "esperados:", expected, "risa máxima:", max(data["laugh"]))
        import onnxruntime as ort

        sess = ort.InferenceSession(str(model_dir / "yamnet.onnx"), providers=["CPUExecutionProvider"])
        whole = sess.run(None, {sess.get_inputs()[0].name: pcm.astype(np.float32) / 32768.0})[0]
        import csv

        with open(model_dir / "yamnet_class_map.csv", encoding="utf-8") as fh:
            names = [r["display_name"] for r in csv.DictReader(fh)]
        sys.path.insert(0, str(WORKER.parent))
        from laugh_worker import LAUGH

        cols = [i for i, name in enumerate(names) if name in LAUGH]
        m = min(len(whole), len(data["laugh"]))
        diff = float(np.abs(whole[:m, cols].max(axis=1) - np.array(data["laugh"][:m])).max())
        print("diferencia bloque a bloque vs. de una vez:", diff)
        ok = abs(len(data["laugh"]) - expected) <= 1 and max(data["laugh"]) < 0.5 and diff < 0.01
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
