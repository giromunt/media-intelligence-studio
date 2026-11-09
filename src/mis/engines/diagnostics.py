"""Detección de dependencias y diagnóstico del entorno."""

from __future__ import annotations

import json
import platform
import sys
from dataclasses import dataclass, field
from pathlib import Path

from mis import __version__
from mis.core import languages
from mis.core.config import Settings
from mis.core.errors import MISError
from mis.core.netpolicy import is_local_url
from mis.core.process import run_quick
from mis.engines import tools
from mis.engines.transcriber import WORKER

OK, WARN, ERROR = "ok", "warn", "error"


@dataclass
class Check:
    key: str
    name: str
    status: str
    version: str = ""
    path: str = ""
    message: str = ""
    hint: str = ""
    extra: dict = field(default_factory=dict)


def check_ffmpeg(settings: Settings) -> list[Check]:
    out = []
    ff = tools.find_ffmpeg(settings)
    if not ff:
        out.append(Check("ffmpeg", "FFmpeg", ERROR, message="No encontrado",
                         hint="Indica la ruta de ffmpeg.exe en Ajustes › Herramientas."))
    else:
        res = run_quick([ff, "-hide_banner", "-version"])
        ver = res.stdout_tail[0].replace("ffmpeg version", "").strip().split(" ")[0] if res.ok and res.stdout_tail else ""
        filt = run_quick([ff, "-hide_banner", "-filters"])
        has_subs = any(" subtitles " in f"{ln} " for ln in filt.stdout_tail)
        if not res.ok:
            out.append(Check("ffmpeg", "FFmpeg", ERROR, path=str(ff), message="No se puede ejecutar", hint=res.stderr_text()[:300]))
        elif not has_subs:
            out.append(Check("ffmpeg", "FFmpeg", WARN, ver, str(ff),
                             "Sin filtro «subtitles» (libass): no podrá incrustar subtítulos.",
                             "Instala una compilación completa de FFmpeg (p. ej. «full» de gyan.dev)."))
        else:
            out.append(Check("ffmpeg", "FFmpeg", OK, ver, str(ff), "Incluye libass para incrustar subtítulos."))
    fp = tools.find_ffprobe(settings)
    if fp:
        res = run_quick([fp, "-hide_banner", "-version"])
        ver = res.stdout_tail[0].replace("ffprobe version", "").strip().split(" ")[0] if res.ok and res.stdout_tail else ""
        out.append(Check("ffprobe", "ffprobe", OK if res.ok else ERROR, ver, str(fp)))
    else:
        out.append(Check("ffprobe", "ffprobe", ERROR, message="No encontrado",
                         hint="Suele estar junto a ffmpeg.exe. Indica su ruta en Ajustes › Herramientas."))
    return out


def check_ytdlp(settings: Settings) -> list[Check]:
    out = []
    cmd = tools.ytdlp_command(settings)
    if not cmd:
        out.append(Check("ytdlp", "yt-dlp", ERROR, message="No instalado", hint=tools.repair_hint()))
    else:
        res = run_quick([*cmd, "--version"], timeout=40)
        if res.ok and res.stdout_tail:
            out.append(Check("ytdlp", "yt-dlp", OK, res.stdout_tail[-1].strip(), " ".join(cmd),
                             "YouTube cambia a menudo: " + tools.ytdlp_update_hint()))
        else:
            out.append(Check("ytdlp", "yt-dlp", ERROR, path=" ".join(cmd), message="No se puede ejecutar",
                             hint=res.stderr_text()[:300]))
    deno = tools.find_deno()
    if deno:
        res = run_quick([deno, "--version"])
        ver = res.stdout_tail[0].split(" ")[1] if res.ok and res.stdout_tail and " " in res.stdout_tail[0] else ""
        out.append(Check("deno", "Deno (JavaScript para YouTube)", OK if res.ok else WARN, ver, str(deno)))
    else:
        out.append(Check("deno", "Deno (JavaScript para YouTube)", WARN, message="No encontrado",
                         hint="yt-dlp lo necesita para YouTube. Ejecuta Instalar.bat de nuevo."))
    return out


def check_whisper(settings: Settings) -> list[Check]:
    cands = tools.whisper_python_candidates(settings)
    if not cands:
        return [Check("whisper", "Whisper", ERROR, message="No hay intérprete de Python",
                      hint="Indica python.exe del entorno de Whisper en Ajustes › Whisper.")]
    tried = []
    for py in cands:
        args = [py, "-u", WORKER, "--probe", "--audio", "-", "--output", "-",
                "--backend", settings.whisper_backend or "auto", "--model", settings.whisper_model,
                "--model-dir", tools.whisper_model_dir(settings)]
        res = run_quick(args, timeout=120)
        info = {}
        for line in res.stdout_tail:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") in ("info", "error"):
                info = ev
        if info.get("type") == "info":
            vers = info.get("versions", {})
            backend = info.get("backend")
            ver = vers.get("openai-whisper") or vers.get("faster-whisper") or ""
            checks = [Check("whisper", f"Whisper ({backend})", OK, ver, str(py),
                            f"Python {vers.get('python', '?')}" + (f" · torch {vers['torch']}" if "torch" in vers else ""),
                            extra={"python": str(py), "backend": backend})]
            if backend == "openai-whisper":
                present = info.get("model_present")
                mfile = info.get("model_file") or ""
                if present:
                    checks.append(Check("whisper_model", f"Modelo «{settings.whisper_model}»", OK, path=mfile))
                elif settings.whisper_allow_download:
                    checks.append(Check("whisper_model", f"Modelo «{settings.whisper_model}»", WARN, path=mfile,
                                        message="No está descargado; se descargará al primer uso (~1,5 GB para medium)."))
                else:
                    checks.append(Check("whisper_model", f"Modelo «{settings.whisper_model}»", ERROR, path=mfile,
                                        message="No encontrado en la carpeta de modelos.",
                                        hint="Indica la carpeta que contiene el .pt en Ajustes › Whisper o permite la descarga."))
            else:
                checks.append(Check("whisper_model", f"Modelo «{settings.whisper_model}»", WARN,
                                    message="faster-whisper: la presencia del modelo se comprueba al transcribir."))
            return checks
        tried.append(f"{py}: {info.get('message') or res.stderr_text()[-200:]}")
    return [Check("whisper", "Whisper", ERROR, message="Ningún intérprete tiene Whisper instalado.",
                  hint="Indica el python.exe de D:\\Whisper\\.venv en Ajustes › Whisper.",
                  extra={"tried": tried})]


def check_ollama(settings: Settings) -> list[Check]:
    from mis.engines.translator import OllamaClient

    if not is_local_url(settings.ollama_url):
        return [Check("ollama", "Ollama", ERROR, path=settings.ollama_url,
                      message="La dirección no es local; los envíos externos están desactivados.")]
    try:
        client = OllamaClient(settings.ollama_url, timeout=5)
        ver = client.version()
        models = client.models()
    except MISError as exc:
        return [Check("ollama", "Ollama", ERROR, path=settings.ollama_url, message=exc.message, hint=exc.hint)]
    want = settings.ollama_model
    has = want in models or (want + ":latest") in models
    checks = [Check("ollama", "Ollama", OK, ver, settings.ollama_url, f"{len(models)} modelos instalados",
                    extra={"models": models})]
    checks.append(Check("ollama_model", f"Modelo de traducción «{want}»", OK if has else ERROR,
                        message="" if has else "No instalado en Ollama.",
                        hint="" if has else f"Ejecuta «ollama pull {want}» o elige otro en Ajustes › Traducción."))
    am, vm = settings.resolved_analysis_model(), settings.resolved_vision_model()
    if am != want:
        ok = am in models or (am + ":latest") in models
        checks.append(Check("analysis_model", f"Modelo de análisis «{am}»", OK if ok else WARN,
                            message="" if ok else "No instalado: no se podrán crear resúmenes ni informes.",
                            hint="" if ok else f"Ejecuta «ollama pull {am}» o elige otro en Ajustes › Análisis."))
    if vm in models or (vm + ":latest") in models:
        try:
            caps = client.show(vm).get("capabilities") or []
        except MISError:
            caps = []
        vision = not caps or "vision" in caps
        checks.append(Check("vision_model", f"Visión «{vm}» (describir capturas)", OK if vision else WARN,
                            message="Puede analizar imágenes en este equipo." if vision else "Este modelo no admite imágenes.",
                            hint="" if vision else "Elige un modelo con visión en Ajustes › Análisis (gemma3:4b la tiene)."))
    elif vm != want:
        checks.append(Check("vision_model", f"Visión «{vm}»", WARN, message="No instalado en Ollama.",
                            hint=f"Ejecuta «ollama pull {vm}» o elige otro en Ajustes › Análisis."))
    return checks


def check_catalan_translator(settings: Settings) -> Check:
    from mis.engines import nmt

    name = "Traductor al catalán (Aina)"
    ready = [m for m in nmt.CATALOG.values() if m.tgt == "ca" and nmt.model_ready(m)]
    pref = (settings.translation_engines or {}).get("ca", "auto")
    if pref == "ollama":
        return Check("nmt_ca", name, OK, message="Desactivado: el catalán se traduce con el modelo de Ollama.")
    if not nmt.package_available():
        return Check("nmt_ca", name, WARN, message="No instalado.", hint=tools.repair_hint())
    if ready:
        return Check("nmt_ca", name, OK, message="Descargado: " + ", ".join(
            f"{languages.name(m.src)}→catalán" for m in ready) + ".")
    return Check("nmt_ca", name, WARN, message="Sin descargar: el catalán se traduce con Gemma (menos fiel).",
                 hint="Descarga «Inglés → catalán» en Ajustes › Traducción (unos 1,9 GB).")


def check_speakers() -> Check:
    from mis.engines import speakers, tools

    name = "Identificación de hablantes"
    if not speakers.package_available() and not tools.is_frozen():
        return Check("speakers", name, WARN, message="No instalado.", hint=tools.repair_hint())
    if speakers.models_ready():
        return Check("speakers", name, OK, path=str(speakers.models_dir()), message="Modelos descargados.")
    return Check("speakers", name, WARN, message="Faltan los modelos (solo hacen falta si identificas hablantes).",
                 hint=f"Descárgalos en Ajustes › Hablantes (unos {speakers.DOWNLOAD_MB} MB).")


def check_fast_whisper(settings: Settings) -> Check:
    from mis.engines import fastwhisper

    name = "Transcripción rápida (faster-whisper)"
    if not fastwhisper.package_available():
        return Check("faster_whisper", name, WARN, message="No instalado en la aplicación.",
                     hint=tools.repair_hint())
    models = fastwhisper.installed_models(settings)
    model = settings.whisper_model
    if model in models:
        active = settings.whisper_backend in ("auto", "faster-whisper")
        return Check("faster_whisper", name, OK, path=str(fastwhisper.model_path(settings, model)),
                     message=f"Modelo «{model}» descargado" + (" · en uso." if active else " (desactivado en Ajustes)."))
    mb = fastwhisper.DOWNLOAD_MB.get(model, 0)
    return Check("faster_whisper", name, WARN,
                 message=f"Falta el modelo «{model}»; se usa Whisper normal (más lento).",
                 hint=f"Descárgalo en Ajustes › Whisper (unos {mb:,} MB desde huggingface.co).".replace(",", "."))


def check_workspace(settings: Settings) -> Check:
    try:
        ws = settings.resolved_workspace()
        probe = ws / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return Check("workspace", "Carpeta de trabajo", OK, path=str(ws))
    except OSError as exc:
        return Check("workspace", "Carpeta de trabajo", ERROR, path=settings.workspace_dir, message=str(exc),
                     hint="Elige otra carpeta en Ajustes › General.")


def check_dictionaries(settings: Settings) -> Check:
    from mis.engines import spelling

    langs = spelling.installed_languages()
    if not settings.spellcheck_translations:
        return Check("dictionaries", "Revisión ortográfica", OK, message="Desactivada en Ajustes › Traducción.")
    if not langs:
        return Check("dictionaries", "Revisión ortográfica", WARN, message="Sin diccionarios instalados.",
                     hint=tools.repair_hint() + " (descarga unos 10 MB de diccionarios de LibreOffice).")
    from mis.core import languages as L

    return Check("dictionaries", "Revisión ortográfica", OK, message=", ".join(L.name(x) for x in langs),
                 path=str(spelling.dictionaries_dir()))


def privacy_check(settings: Settings) -> Check:
    local = is_local_url(settings.ollama_url)
    return Check(
        "privacy", "Privacidad (IA externa)", OK if local else ERROR,
        message=("Modo local: la transcripción, la traducción, las capturas y los informes no se envían a servicios externos."
                 if local else "Configuración no local detectada."),
    )


def run_all(settings: Settings) -> list[Check]:
    tools.clear_cache()
    checks: list[Check] = [
        Check("app", "Media Intelligence Studio", OK, __version__, str(Path(sys.executable)),
              f"Python {platform.python_version()} · {platform.system()} {platform.release()}"),
        check_workspace(settings),
    ]
    checks += check_ffmpeg(settings)
    checks += check_ytdlp(settings)
    checks += check_whisper(settings)
    checks.append(check_fast_whisper(settings))
    checks.append(check_speakers())
    checks.append(check_catalan_translator(settings))
    checks += check_ollama(settings)
    checks.append(check_dictionaries(settings))
    checks.append(privacy_check(settings))
    return checks


def summary(checks: list[Check]) -> str:
    errors = [c for c in checks if c.status == ERROR]
    warns = [c for c in checks if c.status == WARN]
    if errors:
        return f"{len(errors)} problema(s): " + ", ".join(c.name for c in errors)
    if warns:
        return f"Listo con {len(warns)} aviso(s)"
    return "Todo listo"
