"""Convierte YAMNet (Google, Apache 2.0) a ONNX para detectar risas sin TensorFlow.

Se ejecuta en la CI (no en el PC del usuario): descarga el modelo oficial de
TensorFlow Hub, lo exporta con tf2onnx con la entrada ``waveform`` (16 kHz mono,
float32 en [-1, 1], longitud libre), comprueba que ONNX Runtime da los mismos
resultados que TensorFlow y deja en ``--out``:

  yamnet.onnx            el modelo (salida «scores»: [frames, 521], un marco cada 0,48 s)
  yamnet_class_map.csv   nombres de las 521 clases de AudioSet
  LICENSE.txt            aviso de la licencia Apache 2.0 y del cambio hecho

    python packaging/build_yamnet.py --out build/data/yamnet
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sys
from pathlib import Path

HUB = "https://tfhub.dev/google/yamnet/1"
NOTICE = """YAMNet (c) Google LLC. Licencia Apache 2.0: https://www.apache.org/licenses/LICENSE-2.0
Origen: {hub} (tensorflow/models, research/audioset/yamnet).
Cambio: convertido de TensorFlow SavedModel a ONNX con tf2onnx (opset {opset}) por Media
Intelligence Studio. No se han modificado los pesos. Solo se usa la salida de puntuaciones.
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--opset", type=int, default=15)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    import numpy as np
    import tensorflow as tf
    import tensorflow_hub as hub
    import tf2onnx
    import onnxruntime as ort

    model = hub.load(HUB)

    @tf.function(input_signature=[tf.TensorSpec([None], tf.float32, name="waveform")])
    def scores_fn(waveform):
        scores, _emb, _spec = model(waveform)
        return {"scores": tf.identity(scores, name="scores")}

    onnx_path = out / "yamnet.onnx"
    tf2onnx.convert.from_function(scores_fn, input_signature=scores_fn.input_signature, opset=args.opset,
                                  output_path=str(onnx_path))
    shutil.copy(model.class_map_path().numpy().decode("utf-8"), out / "yamnet_class_map.csv")
    (out / "LICENSE.txt").write_text(NOTICE.format(hub=HUB, opset=args.opset), encoding="utf-8")

    # --- comprobación: mismas puntuaciones en TensorFlow y en ONNX Runtime -------------
    rng = np.random.default_rng(0)
    t = np.arange(16000 * 7) / 16000
    samples = {
        "ruido": (rng.standard_normal(16000 * 5) * 0.1).astype(np.float32),
        "tonos": (0.3 * np.sin(2 * np.pi * 440 * t) * (np.sin(2 * np.pi * 0.5 * t) > 0)).astype(np.float32),
        "corto": (rng.standard_normal(8000) * 0.05).astype(np.float32),  # menos de 0,96 s
    }
    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    in_name = sess.get_inputs()[0].name
    worst = 0.0
    for name, wav in samples.items():
        ref = scores_fn(tf.constant(wav))["scores"].numpy()
        got = sess.run(None, {in_name: wav})[0]
        if ref.shape != got.shape:
            print(f"{name}: forma distinta {ref.shape} != {got.shape}")
            return 1
        diff = float(np.abs(ref - got).max())
        worst = max(worst, diff)
        print(f"{name}: {got.shape[0]} marcos, diferencia máxima {diff:.2e}")
    with open(out / "yamnet_class_map.csv", encoding="utf-8") as fh:
        names = [row["display_name"] for row in csv.DictReader(fh)]
    laughs = [n for n in names if "augh" in n or n in ("Giggle", "Snicker", "Chuckle, chortle")]
    print("Clases de risa:", laughs)
    print("Tamaño:", onnx_path.stat().st_size // 1024, "KB")
    if worst > 1e-3 or len(names) != 521 or "Laughter" not in names:
        print("La conversión no coincide con TensorFlow.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
