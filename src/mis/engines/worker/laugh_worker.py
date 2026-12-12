"""Proceso aislado de detección de risas (YAMNet en ONNX Runtime, CPU).

Se ejecuta con el Python de la aplicación (o ``mis-worker.exe laughs`` en la versión
instalada). Lee un WAV de 16 kHz mono por bloques y escribe en JSON, para cada marco
de 0,48 s, la probabilidad de risa (la mayor de las clases de risa de AudioSet) y la
de aplausos y música, que sirven para descartar falsos positivos.

Avance por stdout en líneas JSON:
    {"type": "progress", "fraction": 0.42}
    {"type": "done", "frames": N}
    {"type": "error", "code": "...", "message": "..."}
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import wave

RATE = 16000
HOP = 7680  # 0,48 s
WINDOW = 15360  # 0,96 s
BLOCK_FRAMES = 120  # ~58 s por llamada
LAUGH = ("Laughter", "Baby laughter", "Giggle", "Snicker", "Belly laugh", "Chuckle, chortle")
APPLAUSE = ("Applause", "Clapping", "Cheering")
MUSIC = ("Music",)


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def class_indices(class_map: str) -> dict[str, list[int]]:
    with open(class_map, encoding="utf-8") as fh:
        names = [row["display_name"] for row in csv.DictReader(fh)]
    pick = lambda wanted: [i for i, n in enumerate(names) if n in wanted]  # noqa: E731
    return {"laugh": pick(LAUGH), "applause": pick(APPLAUSE), "music": pick(MUSIC)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--audio", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--classes", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--threads", type=int, default=0)
    args = p.parse_args(argv)
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError:
        emit({"type": "error", "code": "missing", "message": "Falta onnxruntime."})
        return 2
    try:
        idx = class_indices(args.classes)
        if not idx["laugh"]:
            emit({"type": "error", "code": "classes", "message": "El mapa de clases no tiene risas."})
            return 3
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = args.threads or max(1, min(4, (os.cpu_count() or 2) - 1))
        sess = ort.InferenceSession(args.model, sess_options=opts, providers=["CPUExecutionProvider"])
        in_name = sess.get_inputs()[0].name
        with wave.open(args.audio, "rb") as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != RATE:
                emit({"type": "error", "code": "format", "message": "Se esperaba un WAV mono de 16 bits a 16 kHz."})
                return 4
            total = w.getnframes()
            laugh: list[float] = []
            applause: list[float] = []
            music: list[float] = []
            pos = 0
            step = BLOCK_FRAMES * HOP
            while pos < total or pos == 0:
                w.setpos(pos)
                raw = w.readframes(step + WINDOW - HOP)  # marcos completos del bloque
                if not raw:
                    break
                wav = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                scores = sess.run(None, {in_name: wav})[0]
                n = min(len(scores), BLOCK_FRAMES) if pos + step < total else len(scores)
                scores = scores[:n]
                laugh += np.round(scores[:, idx["laugh"]].max(axis=1), 3).tolist()
                applause += np.round(scores[:, idx["applause"]].max(axis=1), 3).tolist() if idx["applause"] else [0.0] * n
                music += np.round(scores[:, idx["music"]].max(axis=1), 3).tolist() if idx["music"] else [0.0] * n
                pos += step
                emit({"type": "progress", "fraction": min(1.0, pos / max(1, total))})
                if pos >= total:
                    break
    except MemoryError:
        emit({"type": "error", "code": "memory", "message": "Memoria insuficiente."})
        return 5
    except Exception as exc:  # noqa: BLE001
        emit({"type": "error", "code": "model", "message": f"{type(exc).__name__}: {exc}"})
        return 6
    tmp = args.output + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"hop": HOP / RATE, "laugh": laugh, "applause": applause, "music": music}, fh)
    os.replace(tmp, args.output)
    emit({"type": "done", "frames": len(laugh)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
