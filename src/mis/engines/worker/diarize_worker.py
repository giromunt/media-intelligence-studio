"""Proceso aislado de identificación de hablantes (sherpa-onnx, CPU).

Se ejecuta con el Python de la aplicación (o con ``mis-worker.exe diarize`` en
la versión instalada). Lee un WAV de 16 kHz mono y escribe los turnos en JSON.
Comunica el avance por stdout en líneas JSON:

    {"type": "progress", "fraction": 0.42}
    {"type": "done", "turns": N, "speakers": K}
    {"type": "error", "code": "...", "message": "..."}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import wave


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def read_wav(path: str):
    import numpy as np

    with wave.open(path, "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("Se esperaba un WAV mono de 16 bits.")
        rate = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    return data, rate


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--audio", required=True)
    p.add_argument("--segmentation", required=True)
    p.add_argument("--embedding", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--num-speakers", type=int, default=0)
    p.add_argument("--threshold", type=float, default=0.3)
    p.add_argument("--threads", type=int, default=0)
    args = p.parse_args(argv)
    try:
        import sherpa_onnx as so
    except ImportError:
        emit({"type": "error", "code": "missing", "message": "sherpa-onnx no está instalado."})
        return 2
    threads = args.threads or max(1, min(8, (os.cpu_count() or 2) - 1))
    try:
        audio, rate = read_wav(args.audio)
        cfg = so.OfflineSpeakerDiarizationConfig(
            segmentation=so.OfflineSpeakerSegmentationModelConfig(
                pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=args.segmentation),
                num_threads=threads),
            embedding=so.SpeakerEmbeddingExtractorConfig(model=args.embedding, num_threads=threads),
            clustering=so.FastClusteringConfig(num_clusters=args.num_speakers if args.num_speakers > 0 else -1,
                                               threshold=args.threshold),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        if not cfg.validate():
            emit({"type": "error", "code": "models", "message": "Los modelos de hablantes no son válidos."})
            return 3
        sd = so.OfflineSpeakerDiarization(cfg)
        if rate != sd.sample_rate:
            emit({"type": "error", "code": "rate", "message": f"Frecuencia {rate} Hz no admitida."})
            return 4

        def cb(done: int, total: int) -> int:
            emit({"type": "progress", "fraction": done / max(1, total)})
            return 0

        result = sd.process(audio, callback=cb).sort_by_start_time()
        turns = [{"start": round(s.start, 3), "end": round(s.end, 3), "speaker": int(s.speaker)} for s in result]
    except MemoryError:
        emit({"type": "error", "code": "memory", "message": "Memoria insuficiente."})
        return 5
    tmp = args.output + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"turns": turns, "threads": threads}, fh)
    os.replace(tmp, args.output)
    emit({"type": "done", "turns": len(turns), "speakers": len({t["speaker"] for t in turns})})
    return 0


if __name__ == "__main__":
    sys.exit(main())
