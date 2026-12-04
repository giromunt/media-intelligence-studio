"""Proceso de transcripción aislado.

Este script se ejecuta con el intérprete de Python donde está instalado Whisper
(por defecto ``D:\\Whisper\\.venv``), que puede ser distinto del de la
aplicación. Solo depende de la biblioteca estándar, numpy y el motor elegido.

Comunica el avance por stdout en líneas JSON:

    {"type": "status",  "message": "..."}
    {"type": "info",    "backend": ..., "model": ..., "language": ..., "duration": ...}
    {"type": "segment", "start": 0.0, "end": 2.5, "text": "..."}
    {"type": "done",    "segments": N}
    {"type": "error",   "code": "...", "message": "..."}

Los segmentos se añaden también a un archivo ``.partial.jsonl`` para poder
reanudar una transcripción interrumpida desde el último segmento completado.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
import wave

# Forzar UTF-8 en los flujos estándar aunque el intérprete use otra codificación.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass

_REAL_STDOUT = sys.stdout


def emit(obj: dict) -> None:
    _REAL_STDOUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    _REAL_STDOUT.flush()


class WorkerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Audio y reanudación
# ---------------------------------------------------------------------------


def load_wav(path: str):
    import numpy as np

    with wave.open(path, "rb") as wf:
        if wf.getsampwidth() != 2 or wf.getnchannels() != 1 or wf.getframerate() != 16000:
            raise WorkerError("bad_audio", "El audio debe ser WAV PCM mono de 16 kHz.")
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def read_partial(path: str, signature: dict) -> list[dict]:
    """Segmentos ya transcritos con los mismos parámetros (o lista vacía)."""
    if not path or not os.path.exists(path):
        return []
    segments: list[dict] = []
    try:
        with open(path, encoding="utf-8") as fh:
            header = json.loads(fh.readline() or "{}")
            if header.get("signature") != signature:
                return []
            for line in fh:
                line = line.strip()
                if line:
                    segments.append(json.loads(line))
    except (OSError, ValueError):
        return []
    return segments


class PartialWriter:
    def __init__(self, path: str, signature: dict, keep: list[dict]) -> None:
        self.path = path
        self.fh = None
        self.segments: list[dict] = list(keep)
        if path:
            self.fh = open(path, "w", encoding="utf-8")
            self.fh.write(json.dumps({"signature": signature}) + "\n")
            for seg in keep:
                self.fh.write(json.dumps(seg, ensure_ascii=False) + "\n")
            self.fh.flush()

    def add(self, seg: dict) -> None:
        self.segments.append(seg)
        if self.fh:
            self.fh.write(json.dumps(seg, ensure_ascii=False) + "\n")
            self.fh.flush()

    def close(self) -> None:
        if self.fh:
            self.fh.close()


# ---------------------------------------------------------------------------
# openai-whisper
# ---------------------------------------------------------------------------

_VERBOSE_LINE = re.compile(r"^\[((?:\d+:)?\d+:\d+\.\d+) --> ((?:\d+:)?\d+:\d+\.\d+)\]\s?(.*)$")
_DETECTED = re.compile(r"Detected language:\s*(.+)$")


def _ts(text: str) -> float:
    parts = [float(p) for p in text.split(":")]
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


class VerboseCapture(io.TextIOBase):
    """Sustituye a stdout mientras openai-whisper imprime cada segmento en
    modo verbose, para retransmitirlos como eventos JSON en tiempo real."""

    def __init__(self, on_segment, on_language) -> None:
        self.buf = ""
        self.on_segment = on_segment
        self.on_language = on_language

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self._line(line.strip())
        return len(s)

    def _line(self, line: str) -> None:
        m = _VERBOSE_LINE.match(line)
        if m:
            self.on_segment(_ts(m.group(1)), _ts(m.group(2)), m.group(3).strip())
            return
        d = _DETECTED.search(line)
        if d:
            self.on_language(d.group(1).strip())


def openai_model_file(name: str, model_dir: str | None) -> str | None:
    """Ruta esperada del .pt para un nombre de modelo (None si no se reconoce)."""
    import whisper  # type: ignore

    url = getattr(whisper, "_MODELS", {}).get(name)
    if not url:
        return None
    root = model_dir or os.path.join(
        os.getenv("XDG_CACHE_HOME", os.path.join(os.path.expanduser("~"), ".cache")), "whisper"
    )
    return os.path.join(root, os.path.basename(url))


# ---------------------------------------------------------------------------
# Tiempos por palabra
# ---------------------------------------------------------------------------
# Los tiempos de segmento de Whisper son aproximados (ventanas de 30 s, saltos de
# 20 ms y el inicio suele pegarse al final del segmento anterior): en vídeos con
# habla continua los subtítulos aparecen tarde. Con ``word_timestamps`` cada
# palabra lleva su tiempo; el segmento empieza en su primera palabra y termina en
# la última, y los segmentos largos se parten por palabras con su tiempo real
# (no repartiendo la duración por caracteres).

MAX_CHARS = 84  # dos líneas de 42
MAX_SECONDS = 7.0
_BREAK_AFTER = (".", "?", "!", "…", ";", ":", ",")


def split_by_words(words: list, max_chars: int = MAX_CHARS, max_seconds: float = MAX_SECONDS) -> list[dict]:
    """``words``: [(inicio, fin, texto)] de un segmento. Devuelve segmentos ``{start, end, text}``
    con los tiempos de sus propias palabras, partidos por signos de puntuación o, si no hay,
    por palabras, para no pasar de ``max_chars`` ni de ``max_seconds``."""
    words = [(float(a), float(b), str(t)) for a, b, t in words if str(t).strip()]
    if not words:
        return []
    out: list[dict] = []
    cur: list = []

    def text_of(ws) -> str:
        return " ".join("".join(w[2] for w in ws).split())

    def flush(ws) -> None:
        if ws:
            out.append({"start": round(ws[0][0], 3), "end": round(max(ws[-1][1], ws[0][0] + 0.2), 3),
                        "text": text_of(ws)})

    for w in words:
        cand = cur + [w]
        too_long = len(text_of(cand)) > max_chars or (cur and w[1] - cur[0][0] > max_seconds)
        if cur and too_long:
            # cortar en el último signo de puntuación del tramo si deja algo razonable
            cut = max((i for i, x in enumerate(cur) if x[2].strip().endswith(_BREAK_AFTER) and i >= 2), default=None)
            if cut is not None and cut < len(cur) - 1:
                flush(cur[:cut + 1])
                cur = cur[cut + 1:] + [w]
            else:
                flush(cur)
                cur = [w]
        else:
            cur = cand
    flush(cur)
    return out


def _segment_dicts(start: float, end: float, text: str, words) -> list[dict]:
    """Segmentos a emitir para un segmento de Whisper (por palabras si las hay)."""
    pieces = split_by_words(words) if words else []
    if pieces and "".join(p["text"] for p in pieces).replace(" ", "") == " ".join(text.split()).replace(" ", ""):
        return pieces
    return [{"start": round(start, 3), "end": round(end, 3), "text": text}] if text else []


def _prompt(args, keep: list) -> str:
    """Contexto inicial para Whisper: vocabulario del trabajo + final del texto ya transcrito."""
    vocab = (args.vocabulary or "").strip()[:200]
    tail = " ".join(s["text"] for s in keep[-6:]).strip()
    if not vocab:
        return tail[-400:]
    if not tail:
        return vocab
    return vocab + ". " + tail[-(398 - len(vocab)):]


def run_openai(args, audio, keep: list[dict], writer: PartialWriter) -> tuple[str | None, int]:
    try:
        import torch  # type: ignore
        import whisper  # type: ignore
    except ImportError as exc:
        raise WorkerError("backend_missing", f"openai-whisper no está instalado en este entorno: {exc}")

    if args.threads > 0:
        torch.set_num_threads(args.threads)

    model_ref = args.model
    if os.path.isfile(model_ref):
        pass  # ruta directa a un .pt
    else:
        expected = openai_model_file(model_ref, args.model_dir or None)
        if expected is None:
            raise WorkerError("model_unknown", f"Modelo de Whisper desconocido: {model_ref}")
        if not os.path.exists(expected) and not args.allow_download:
            raise WorkerError(
                "model_missing",
                f"El modelo «{model_ref}» no está instalado (se esperaba en {expected}).",
            )
    emit({"type": "status", "message": f"Cargando el modelo {args.model}…"})
    model = whisper.load_model(model_ref, device="cpu", download_root=args.model_dir or None)

    language = None if args.language in ("", "auto") else args.language
    detected: dict = {}
    offset = keep[-1]["end"] if keep else 0.0

    def on_segment(start: float, end: float, text: str) -> None:
        if not text:
            return
        seg = {"start": round(start, 3), "end": round(end, 3), "text": text}
        writer.add(seg)
        emit({"type": "segment", **seg})

    def on_language(lang_name: str) -> None:
        detected["name"] = lang_name
        emit({"type": "status", "message": f"Idioma detectado: {lang_name}"})

    kwargs = dict(
        language=language,
        task="transcribe",
        verbose=True,
        fp16=False,
        condition_on_previous_text=True,
        word_timestamps=True,  # los tiempos impresos se ajustan a la primera y última palabra
    )
    if keep:
        kwargs["initial_prompt"] = _prompt(args, keep)
        kwargs["clip_timestamps"] = [float(offset)]
    elif args.vocabulary:
        kwargs["initial_prompt"] = _prompt(args, [])
    emit({"type": "status", "message": "Transcribiendo…" if not keep else f"Reanudando desde {offset:.1f} s…"})
    sys.stdout = VerboseCapture(on_segment, on_language)
    try:
        try:
            result = model.transcribe(audio, **kwargs)
        except TypeError:
            # Versión antigua sin clip_timestamps o sin tiempos por palabra: se repite desde el principio.
            if "clip_timestamps" not in kwargs and "word_timestamps" not in kwargs:
                raise
            kwargs.pop("clip_timestamps", None)
            kwargs.pop("word_timestamps", None)
            kwargs.pop("initial_prompt", None)
            if args.vocabulary:
                kwargs["initial_prompt"] = _prompt(args, [])
            keep.clear()
            writer.segments.clear()
            result = model.transcribe(audio, **kwargs)
    finally:
        sys.stdout.flush()
        sys.stdout = _REAL_STDOUT
    return result.get("language") or language, len(result.get("segments", []))


# ---------------------------------------------------------------------------
# faster-whisper
# ---------------------------------------------------------------------------


def run_faster(args, audio, keep: list[dict], writer: PartialWriter) -> tuple[str | None, int]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as exc:
        raise WorkerError("backend_missing", f"faster-whisper no está instalado en este entorno: {exc}")
    emit({"type": "status", "message": f"Cargando el modelo {args.model}…"})
    try:
        if args.model_path and not os.path.isfile(os.path.join(args.model_path, "model.bin")):
            raise WorkerError("model_missing", f"El modelo «{args.model}» de faster-whisper no está descargado.")
        if args.model_path:  # modelo descargado por la aplicación: nunca se conecta a Internet
            model = WhisperModel(args.model_path, device="cpu", compute_type=args.compute_type or "int8",
                                 cpu_threads=args.threads or 0, local_files_only=True)
        else:
            model = WhisperModel(
                args.model,
                device="cpu",
                compute_type=args.compute_type or "int8",
                cpu_threads=args.threads or 0,
                download_root=args.model_dir or None,
                local_files_only=not args.allow_download,
            )
    except Exception as exc:  # el modelo no está en caché y no se permite descargar
        msg = str(exc)
        if not args.allow_download and ("local" in msg.lower() or "snapshot" in msg.lower() or "not found" in msg.lower()):
            raise WorkerError("model_missing", f"El modelo «{args.model}» de faster-whisper no está descargado. {msg}")
        raise
    language = None if args.language in ("", "auto") else args.language
    kwargs = dict(language=language, task="transcribe", vad_filter=True, beam_size=5, word_timestamps=True)
    if keep:
        kwargs["clip_timestamps"] = [float(keep[-1]["end"])]
        kwargs["initial_prompt"] = _prompt(args, keep)
    elif args.vocabulary:
        kwargs["initial_prompt"] = _prompt(args, [])
    try:
        segments, info = model.transcribe(audio, **kwargs)
    except TypeError:
        kwargs.pop("clip_timestamps", None)
        kwargs.pop("initial_prompt", None)
        if args.vocabulary:
            kwargs["initial_prompt"] = _prompt(args, [])
        keep.clear()
        writer.segments.clear()
        segments, info = model.transcribe(audio, **kwargs)
    emit({"type": "status", "message": f"Idioma: {info.language} (probabilidad {info.language_probability:.2f})"})
    n = 0
    for s in segments:
        text = s.text.strip()
        if not text:
            continue
        words = [(w.start, w.end, w.word) for w in (getattr(s, "words", None) or [])]
        for seg in _segment_dicts(s.start, s.end, text, words):
            writer.add(seg)
            emit({"type": "segment", **seg})
            n += 1
    return info.language, n


# ---------------------------------------------------------------------------


def pick_backend(name: str) -> str:
    if name in ("openai-whisper", "faster-whisper"):
        return name
    try:
        import whisper  # type: ignore  # noqa: F401

        return "openai-whisper"
    except ImportError:
        pass
    try:
        import faster_whisper  # type: ignore  # noqa: F401

        return "faster-whisper"
    except ImportError:
        raise WorkerError(
            "backend_missing",
            "No hay ningún motor Whisper instalado en este intérprete de Python "
            "(se buscó openai-whisper y faster-whisper).",
        )


def versions(backend: str) -> dict:
    out = {"python": sys.version.split()[0]}
    try:
        from importlib.metadata import version

        for pkg in ("openai-whisper", "faster-whisper", "torch", "ctranslate2", "numpy"):
            try:
                out[pkg] = version(pkg)
            except Exception:
                pass
    except ImportError:
        pass
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--audio", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--model", default="medium")
    p.add_argument("--backend", default="auto")
    p.add_argument("--language", default="auto")
    p.add_argument("--model-dir", default="")
    p.add_argument("--model-path", default="", help="carpeta local de un modelo faster-whisper")
    p.add_argument("--allow-download", type=int, default=0)
    p.add_argument("--threads", type=int, default=0)
    p.add_argument("--compute-type", default="int8")
    p.add_argument("--partial", default="")
    p.add_argument("--vocabulary", default="", help="nombres y términos que deben escribirse así")
    p.add_argument("--probe", action="store_true", help="solo comprobar instalación")
    args = p.parse_args(argv)

    try:
        backend = pick_backend(args.backend)
        if args.probe:
            info = {"type": "info", "backend": backend, "versions": versions(backend)}
            if backend == "openai-whisper":
                try:
                    f = openai_model_file(args.model, args.model_dir or None)
                    info["model_file"] = f
                    info["model_present"] = bool(f and os.path.exists(f))
                except Exception as exc:  # pragma: no cover
                    info["model_error"] = str(exc)
            emit(info)
            return 0

        signature = {
            "backend": backend,
            "model": args.model,
            "language": args.language,
            "audio_size": os.path.getsize(args.audio),
            "timing": "words",  # parciales de versiones anteriores (tiempos por segmento) no se mezclan
        }
        keep = read_partial(args.partial, signature)
        audio = load_wav(args.audio)
        duration = len(audio) / 16000.0
        emit({
            "type": "info",
            "backend": backend,
            "model": args.model,
            "language": args.language,
            "duration": duration,
            "resumed_segments": len(keep),
            "versions": versions(backend),
        })
        for seg in keep:
            emit({"type": "segment", **seg, "resumed": True})
        writer = PartialWriter(args.partial, signature, keep)
        t0 = time.time()
        try:
            runner = run_openai if backend == "openai-whisper" else run_faster
            language, _ = runner(args, audio, keep, writer)
        finally:
            writer.close()
        # Resultado final: segmentos reanudados + nuevos.
        segments = writer.segments
        with open(args.output, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "language": language,
                    "segments": segments,
                    "meta": {
                        "engine": backend,
                        "model": args.model,
                        "language_forced": args.language not in ("", "auto"),
                        "elapsed_s": round(time.time() - t0, 1),
                        "versions": versions(backend),
                    },
                },
                fh,
                ensure_ascii=False,
            )
        emit({"type": "done", "segments": len(segments), "language": language})
        return 0
    except WorkerError as exc:
        emit({"type": "error", "code": exc.code, "message": exc.message})
        return 2
    except MemoryError:
        emit({"type": "error", "code": "memory", "message": "Memoria insuficiente para este modelo."})
        return 3
    except Exception as exc:  # pragma: no cover - errores imprevistos del motor
        import traceback

        emit({"type": "error", "code": "unexpected", "message": f"{type(exc).__name__}: {exc}"})
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
