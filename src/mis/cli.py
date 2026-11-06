"""Utilidades de línea de órdenes (diagnóstico y procesamiento sin interfaz).

    python -m mis.cli diagnose
    python -m mis.cli process "D:\\videos\\charla.mp4" --lang es --to en ca --video both
    python -m mis.cli process https://youtu.be/xxxx --to es

No sustituyen a la interfaz: sirven para instalar, validar y automatizar.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from mis.core.config import load_settings
from mis.core.logging_setup import setup_logging

SYMBOL = {"ok": "OK ", "warn": "AVISO", "error": "ERROR"}


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode())


def cmd_diagnose(_args) -> int:
    from mis.engines import diagnostics as diag

    checks = diag.run_all(load_settings())
    for c in checks:
        line = f"  [{SYMBOL.get(c.status, c.status):5}] {c.name}"
        if c.version:
            line += f" {c.version}"
        if c.message:
            line += f" - {c.message}"
        _safe_print(line)
        if c.hint and c.status != "ok":
            _safe_print(f"           -> {c.hint}")
    _safe_print("  " + diag.summary(checks))
    return 1 if any(c.status == "error" for c in checks) else 0


class _ConsoleReporter:
    def __init__(self) -> None:
        self._last = ""

    def stage(self, job, stage, state, message=""):
        _safe_print(f"- {stage.value}: {state.value} {message}")

    def progress(self, job, fraction, text):
        msg = f"  {text}" + (f" ({fraction * 100:.0f} %)" if fraction is not None else "")
        if msg != self._last:
            self._last = msg

    def log(self, job, message):
        _safe_print(f"  {message}")

    def segment(self, job, seg):
        _safe_print(f"    [{seg.start:7.1f}] {seg.text}")


def cmd_process(args) -> int:
    from mis.jobs.model import JobOptions, SourceKind
    from mis.jobs.pipeline import Pipeline
    from mis.jobs.store import JobStore, classify_path

    settings = load_settings()
    store = JobStore(settings.resolved_workspace())
    src = args.source
    if src.lower().startswith(("http://", "https://")):
        kind = SourceKind.URL
    else:
        kind = classify_path(Path(src))
        if kind is None:
            _safe_print("Formato de archivo no admitido.")
            return 2
        src = str(Path(src).resolve())
    from mis.subtitles.formats import parse_clock_input

    video_outputs = {"none": [], "soft": ["soft"], "burn": ["burn"], "both": ["soft", "burn"],
                     "plain": ["plain"], "all": ["plain", "soft", "burn"]}[args.video]
    opts = JobOptions(
        mode=args.mode,
        source_language=args.lang,
        whisper_model=args.model or settings.whisper_model,
        target_languages=args.to or [],
        formats=args.formats,
        video_outputs=video_outputs,
        output_format=args.format,
        trim_start=parse_clock_input(args.start or ""),
        trim_end=parse_clock_input(args.end or ""),
        trim_exact=not args.fast_cut,
        subtitle_path=args.subs or "",
        download_quality=args.quality or settings.download_quality,
    )
    job = store.create(kind, src, opts)
    _safe_print(f"Trabajo {job.id} en {job.dir}")
    ok = Pipeline(job, settings, _ConsoleReporter()).run()
    job = store.load(job.id)
    if not ok:
        _safe_print(f"ERROR: {job.error.get('message')} {job.error.get('hint', '')}")
        return 1
    for o in job.outputs:
        _safe_print(f"  -> {job.path(o.path)}")
    return 0


def cmd_dictionaries(_args) -> int:
    from mis.engines import spelling

    missing = [lang for lang in spelling.SOURCES if lang not in spelling.installed_languages()]
    if not missing:
        _safe_print("  Diccionarios ortográficos ya instalados: " + ", ".join(spelling.installed_languages()))
        return 0
    _safe_print("  Descargando diccionarios ortográficos de LibreOffice (github.com): " + ", ".join(missing))
    got = spelling.download(missing)
    _safe_print("  Instalados: " + (", ".join(got) or "ninguno"))
    return 0 if set(got) == set(missing) else 1


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    p = argparse.ArgumentParser(prog="mis")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("diagnose", help="comprobar herramientas")
    sub.add_parser("dictionaries", help="descargar diccionarios ortográficos")
    pr = sub.add_parser("process", help="procesar un archivo o enlace sin interfaz")
    pr.add_argument("source")
    pr.add_argument("--lang", default=None, help="idioma del audio (es, ca, en...). Por defecto: automático")
    pr.add_argument("--model", default=None)
    pr.add_argument("--to", nargs="*", help="idiomas destino")
    pr.add_argument("--formats", nargs="*", default=["txt", "srt", "vtt"])
    pr.add_argument("--mode", choices=["subtitles", "media"], default="subtitles",
                    help="media = solo descargar/convertir el vídeo o el audio")
    pr.add_argument("--video", choices=["none", "plain", "burn", "soft", "both", "all"], default="none")
    pr.add_argument("--format", choices=["mp4", "mkv", "mov", "webm", "mp3", "m4a", "wav"], default="mp4")
    pr.add_argument("--start", default=None, help="recortar desde (1:23, 01:02:03 o segundos)")
    pr.add_argument("--end", default=None, help="recortar hasta")
    pr.add_argument("--fast-cut", action="store_true", help="corte rápido sin recodificar")
    pr.add_argument("--subs", default=None, help="VTT/SRT existente en lugar de Whisper")
    pr.add_argument("--quality", default=None)
    args = p.parse_args(argv)
    return {"diagnose": cmd_diagnose, "process": cmd_process, "dictionaries": cmd_dictionaries}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
