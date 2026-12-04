"""Comprobación real de la sincronía de los subtítulos (se ejecuta en GitHub Actions).

Construye un audio de habla casi continua repitiendo una grabación limpia de dominio
público (el discurso de J. F. Kennedy que usa Whisper en sus pruebas) con pausas cortas,
lo transcribe con faster-whisper y compara el inicio de cada segmento con el inicio real
de la voz (en audio limpio, el silencio entre frases se detecta con fiabilidad).

Se comparan los tiempos por segmento (versiones ≤ 0.8.1) y los tiempos por palabra
(0.8.2). Termina con error si con palabras el desfase medio supera 0,35 s.

Uso: python packaging/sync_check.py <jfk.flac> [modelo]
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SR = 16000


def speech_onsets(x: np.ndarray, min_pause: float = 0.18) -> list[float]:
    """Instantes en que empieza a sonar la voz tras un silencio de al menos ``min_pause`` s."""
    hop = int(SR * 0.01)
    n = len(x) // hop
    e = np.sqrt((x[: n * hop].reshape(n, hop) ** 2).mean(1)) + 1e-9
    db = 20 * np.log10(e)
    thr = np.percentile(db, 10) + 18
    on = db > thr
    onsets, silent = [], 999
    for i, v in enumerate(on):
        if v:
            if silent * 0.01 >= min_pause:
                onsets.append(i * 0.01)
            silent = 0
        else:
            silent += 1
    return onsets


def main() -> int:
    import soundfile as sf
    from faster_whisper import WhisperModel

    from mis.engines.worker.whisper_worker import _segment_dicts

    jfk, sr = sf.read(sys.argv[1], dtype="float32")
    if jfk.ndim > 1:
        jfk = jfk.mean(1)
    if sr != SR:  # remuestreo lineal a 16 kHz (suficiente para Whisper)
        t = np.arange(0, len(jfk) / sr, 1 / SR)
        jfk = np.interp(t, np.arange(len(jfk)) / sr, jfk).astype(np.float32)
    model_name = sys.argv[2] if len(sys.argv) > 2 else "medium"
    gaps = [2.5, 0.35, 0.5, 0.3, 0.6, 0.4, 0.3, 0.45]  # habla casi continua, como un informativo
    parts = []
    for g in gaps:
        parts += [np.zeros(int(SR * g), np.float32), jfk]
    audio = np.concatenate(parts + [np.zeros(SR, np.float32)])
    onsets = speech_onsets(audio)
    print(f"Audio de prueba: {len(audio) / SR:.1f} s, {len(onsets)} arranques de voz detectados")

    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    results = {}
    for label, words in (("por segmento (≤0.8.1)", False), ("por palabra (0.8.2)", True)):
        segs, _ = model.transcribe(audio, language="en", vad_filter=True, beam_size=5, word_timestamps=words)
        out = []
        for s in segs:
            text = s.text.strip()
            if not text:
                continue
            if words:
                out += _segment_dicts(s.start, s.end, text, [(w.start, w.end, w.word) for w in s.words or []])
            else:
                out.append({"start": s.start, "end": s.end, "text": text})
        errs = [min((s["start"] - o for o in onsets), key=abs) for s in out]
        results[label] = errs
        mean_abs = float(np.mean(np.abs(errs)))
        late = float(np.mean([e for e in errs if e > 0] or [0]))
        print(f"\n== {label}: {len(out)} segmentos · desfase medio {mean_abs:.2f} s · "
              f"llegan tarde {sum(e > 0.25 for e in errs)} · máximo {max(errs, key=abs):+.2f} s · retraso medio {late:.2f} s")
        for s, e in list(zip(out, errs))[:14]:
            print(f"  {s['start']:7.2f}  {e:+.2f}  {s['text'][:60]}")
    new = float(np.mean(np.abs(results["por palabra (0.8.2)"])))
    old = float(np.mean(np.abs(results["por segmento (≤0.8.1)"])))
    print(f"\nResultado: desfase medio {old:.2f} s → {new:.2f} s")
    return 0 if new <= 0.35 else 1


if __name__ == "__main__":
    raise SystemExit(main())
