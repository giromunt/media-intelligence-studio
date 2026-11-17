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
from mis.core.errors import MISError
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
        doc_transcript="transcript" in (args.docs or []),
        doc_summary="summary" in (args.docs or []),
        doc_report="report" in (args.docs or []),
        doc_guide="guide" in (args.docs or []),
        captures=args.captures,
        doc_formats=args.doc_formats,
        doc_timestamps=not args.no_timestamps,
        doc_language=args.doc_lang,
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


def cmd_fw_download(args) -> int:
    from mis.core.config import save_settings
    from mis.engines import fastwhisper

    settings = load_settings()
    model = args.model or settings.whisper_model
    if fastwhisper.model_ready(settings, model):
        _safe_print(f"  El modelo rápido «{model}» ya está descargado en {fastwhisper.model_path(settings, model)}")
        return 0
    mb = fastwhisper.DOWNLOAD_MB.get(model, 0)
    _safe_print(f"  Descargando el modelo «{model}» de faster-whisper desde {fastwhisper.SOURCE_HOST} "
                f"(unos {mb} MB). Solo se descarga el modelo; no se envía ningún dato tuyo.")
    try:
        dest = fastwhisper.download(settings, model)
    except MISError as exc:
        _safe_print(f"ERROR: {exc.message} {exc.hint}")
        return 1
    if settings.whisper_backend == "openai-whisper":
        _safe_print("  Aviso: en Ajustes › Whisper está elegido «openai-whisper»; cámbialo a «Automático» para usarlo.")
    save_settings(settings)
    _safe_print(f"  Listo: {dest}")
    return 0


def cmd_book(args) -> int:
    """Traduce un EPUB desde la línea de órdenes."""
    from mis.engines import booktrans
    from mis.engines.translator import parse_glossary

    settings = load_settings()
    src = Path(args.epub)
    dest = Path(args.output) if args.output else src.with_name(f"{src.stem}.{args.to}.epub")
    work = settings.resolved_workspace() / "libros" / src.stem
    last = [-1]

    def prog(frac, text):
        pct = int((frac or 0) * 100)
        if pct != last[0] and pct % 5 == 0:
            last[0] = pct
            _safe_print(f"  {pct:3d} %")

    try:
        stats = booktrans.translate_book(settings, src, dest, args.to, work, args.source,
                                         parse_glossary(settings.glossary), progress=prog, log=_safe_print)
    except MISError as exc:
        _safe_print(f"ERROR: {exc.message} {exc.hint}")
        return 1
    _safe_print(f"  Listo: {dest} ({stats['units']} párrafos; {stats['failed']} sin traducir)")
    return 0


def cmd_nmt_download(args) -> int:
    from mis.engines import nmt

    src, _, tgt = args.pair.partition("-")
    m = nmt.find(src, tgt)
    if m is None:
        _safe_print("  Pares disponibles: " + ", ".join(x.pair for x in nmt.CATALOG.values()))
        return 2
    if nmt.model_ready(m):
        _safe_print(f"  {m.label} ya está descargado en {nmt.model_dir(m)}")
        return 0
    _safe_print(f"  Descargando {m.label} desde {m.host} (unos {m.approx_mb} MB). "
                "Solo se descarga el modelo; no se envía ningún dato tuyo.")
    try:
        dest = nmt.download_model(m)
    except MISError as exc:
        _safe_print(f"ERROR: {exc.message} {exc.hint}")
        if getattr(exc, "detail", ""):
            _safe_print(f"  Detalle: {exc.detail}")
        return 1
    _safe_print(f"  Listo: {dest}")
    return 0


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
    pr.add_argument("--docs", nargs="*", choices=["transcript", "summary", "report", "guide"], default=[],
                    help="documentos a crear (cada uno opcional)")
    pr.add_argument("--doc-formats", nargs="*", choices=["docx", "pdf"], default=["docx", "pdf"])
    pr.add_argument("--doc-lang", default="es", help="idioma del resumen, informe y guía")
    pr.add_argument("--no-timestamps", action="store_true", help="documentos sin minutos")
    pr.add_argument("--captures", action="store_true", help="guardar las capturas como imágenes")
    fw = sub.add_parser("fw-download", help="descargar un modelo rápido de faster-whisper (huggingface.co)")
    fw.add_argument("--model", default=None)
    nd = sub.add_parser("nmt-download", help="descargar un traductor especializado (Aina, OPUS-MT)")
    nd.add_argument("pair", nargs="?", default="en-ca", help="par de idiomas, p. ej. en-ca")
    bk = sub.add_parser("book", help="traducir un libro EPUB conservando el formato")
    bk.add_argument("epub")
    bk.add_argument("--to", required=True, help="idioma de destino (es, ca, en…)")
    bk.add_argument("--source", default=None, help="idioma original (por defecto, el que indica el libro)")
    bk.add_argument("--output", default=None)
    args = p.parse_args(argv)
    return {"diagnose": cmd_diagnose, "process": cmd_process, "dictionaries": cmd_dictionaries,
            "fw-download": cmd_fw_download, "nmt-download": cmd_nmt_download,
            "book": cmd_book}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
