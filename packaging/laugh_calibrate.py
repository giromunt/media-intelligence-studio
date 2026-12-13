"""CI: ¿qué puntuación da el detector a risas reales, solas y mezcladas con voz?

Descarga 8 clips de «laughing» del conjunto ESC-50 (GitHub, solo para medir, no se
distribuyen) y la voz de prueba de Whisper (jfk.flac). Imprime la puntuación de risa
por marco con distintas proporciones risa/voz para ajustar los umbrales.

    python packaging/laugh_calibrate.py build/data/yamnet
"""

from __future__ import annotations

import csv
import io
import sys
import urllib.request
from pathlib import Path

import numpy as np
import onnxruntime as ort
import soundfile as sf

ESC = "https://raw.githubusercontent.com/karolpiczak/ESC-50/master/"
JFK = "https://github.com/openai/whisper/raw/main/tests/jfk.flac"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "mis" / "engines" / "worker"))
from laugh_worker import LAUGH  # noqa: E402


def load(url: str) -> np.ndarray:
    data, sr = sf.read(io.BytesIO(urllib.request.urlopen(url, timeout=60).read()), dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    n = int(len(data) * 16000 / sr)
    return np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)


def main() -> int:
    d = Path(sys.argv[1])
    sess = ort.InferenceSession(str(d / "yamnet.onnx"), providers=["CPUExecutionProvider"])
    with open(d / "yamnet_class_map.csv", encoding="utf-8") as fh:
        names = [r["display_name"] for r in csv.DictReader(fh)]
    cols = [i for i, n in enumerate(names) if n in LAUGH]
    meta = urllib.request.urlopen(ESC + "meta/esc50.csv", timeout=60).read().decode()
    files = [r["filename"] for r in csv.DictReader(io.StringIO(meta)) if r["category"] == "laughing"][:8]
    speech = load(JFK)
    speech = np.tile(speech, 2)
    rms = lambda x: float(np.sqrt(np.mean(x ** 2)) + 1e-9)  # noqa: E731
    print("ratio = risa/voz en RMS · valores: máximo y media de los marcos con risa (> 0,05)")
    for f in files:
        laugh = load(ESC + "audio/" + f)
        laugh = laugh[np.abs(laugh) > 1e-4] if np.any(np.abs(laugh) > 1e-4) else laugh
        row = [f]
        for ratio in (None, 1.0, 0.5, 0.25):
            if ratio is None:
                x = laugh
            else:
                x = speech[:max(len(laugh), 16000 * 4)].copy()
                seg = laugh[:len(x)] * (rms(x) * ratio / rms(laugh))
                x[:len(seg)] += seg
            s = sess.run(None, {sess.get_inputs()[0].name: x})[0][:, cols].max(axis=1)
            top = names[int(np.argmax(sess.run(None, {sess.get_inputs()[0].name: x})[0].mean(axis=0)))]
            row.append(f"{'sola' if ratio is None else ratio}: máx {s.max():.2f} (clase dominante {top})")
        print(" | ".join(row))
    s = sess.run(None, {sess.get_inputs()[0].name: speech})[0][:, cols].max(axis=1)
    print(f"voz sola: máx {s.max():.3f}, media {s.mean():.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
