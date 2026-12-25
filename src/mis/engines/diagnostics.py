"""Detección de dependencias y diagnóstico del entorno."""

from __future__ import annotations
from mis.i18n import tr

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
        out.append(Check("ffmpeg", "FFmpeg", ERROR, message=tr("No encontrado"),
                         hint=tr("Indica la ruta de ffmpeg.exe en Ajustes › Herramientas.")))
    else:
        res = run_quick([ff, "-hide_banner", "-version"])
        ver = res.stdout_tail[0].replace("ffmpeg version", "").strip().split(" ")[0] if res.ok and res.stdout_tail else ""
        filt = run_quick([ff, "-hide_banner", "-filters"])
        has_subs = any(" subtitles " in f"{ln} " for ln in filt.stdout_tail)
        if not res.ok:
            out.append(Check("ffmpeg", "FFmpeg", ERROR, path=str(ff), message=tr("No se puede ejecutar"), hint=res.stderr_text()[:300]))
        elif not has_subs:
            out.append(Check("ffmpeg", "FFmpeg", WARN, ver, str(ff),
                             tr("Sin filtro «subtitles» (libass): no podrá incrustar subtítulos."),
                             tr("Instala una compilación completa de FFmpeg (p. ej. «full» de gyan.dev).")))
        else:
            out.append(Check("ffmpeg", "FFmpeg", OK, ver, str(ff), tr("Incluye libass para incrustar subtítulos.")))
    fp = tools.find_ffprobe(settings)
    if fp:
        res = run_quick([fp, "-hide_banner", "-version"])
        ver = res.stdout_tail[0].replace("ffprobe version", "").strip().split(" ")[0] if res.ok and res.stdout_tail else ""
        out.append(Check("ffprobe", "ffprobe", OK if res.ok else ERROR, ver, str(fp)))
    else:
        out.append(Check("ffprobe", "ffprobe", ERROR, message=tr("No encontrado"),
                         hint=tr("Suele estar junto a ffmpeg.exe. Indica su ruta en Ajustes › Herramientas.")))
    return out


def check_ytdlp(settings: Settings) -> list[Check]:
    out = []
    cmd = tools.ytdlp_command(settings)
    if not cmd:
        out.append(Check("ytdlp", "yt-dlp", ERROR, message=tr("No instalado"), hint=tools.repair_hint()))
    else:
        res = run_quick([*cmd, "--version"], timeout=40)
        if res.ok and res.stdout_tail:
            out.append(Check("ytdlp", "yt-dlp", OK, res.stdout_tail[-1].strip(), " ".join(cmd),
                             tr("YouTube cambia a menudo: ") + tools.ytdlp_update_hint()))
        else:
            out.append(Check("ytdlp", "yt-dlp", ERROR, path=" ".join(cmd), message=tr("No se puede ejecutar"),
                             hint=res.stderr_text()[:300]))
    deno = tools.find_deno()
    if deno:
        res = run_quick([deno, "--version"])
        ver = res.stdout_tail[0].split(" ")[1] if res.ok and res.stdout_tail and " " in res.stdout_tail[0] else ""
        out.append(Check("deno", tr("Deno (JavaScript para YouTube)"), OK if res.ok else WARN, ver, str(deno)))
    else:
        out.append(Check("deno", tr("Deno (JavaScript para YouTube)"), WARN, message=tr("No encontrado"),
                         hint=tr("yt-dlp lo necesita para YouTube. Ejecuta Instalar.bat de nuevo.")))
    return out


def check_whisper(settings: Settings) -> list[Check]:
    cands = tools.whisper_python_candidates(settings)
    if not cands:
        return [Check("whisper", "Whisper", ERROR, message=tr("No hay intérprete de Python"),
                      hint=tr("Indica python.exe del entorno de Whisper en Ajustes › Whisper."))]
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
            checks = [Check("whisper", tr("Whisper ({backend})", backend = backend), OK, ver, str(py),
                            tr("Python {v}", v = vers.get('python', '?')) + (tr(" · torch {v}", v = vers['torch']) if "torch" in vers else ""),
                            extra={"python": str(py), "backend": backend})]
            if backend == "openai-whisper":
                present = info.get("model_present")
                mfile = info.get("model_file") or ""
                if present:
                    checks.append(Check("whisper_model", tr("Modelo «{whisper_model}»", whisper_model = settings.whisper_model), OK, path=mfile))
                elif settings.whisper_allow_download:
                    checks.append(Check("whisper_model", tr("Modelo «{whisper_model}»", whisper_model = settings.whisper_model), WARN, path=mfile,
                                        message=tr("No está descargado; se descargará al primer uso (~1,5 GB para medium).")))
                else:
                    checks.append(Check("whisper_model", tr("Modelo «{whisper_model}»", whisper_model = settings.whisper_model), ERROR, path=mfile,
                                        message=tr("No encontrado en la carpeta de modelos."),
                                        hint=tr("Indica la carpeta que contiene el .pt en Ajustes › Whisper o permite la descarga.")))
            else:
                checks.append(Check("whisper_model", tr("Modelo «{whisper_model}»", whisper_model = settings.whisper_model), WARN,
                                    message=tr("faster-whisper: la presencia del modelo se comprueba al transcribir.")))
            return checks
        tried.append(f"{py}: {info.get('message') or res.stderr_text()[-200:]}")
    return [Check("whisper", "Whisper", ERROR, message=tr("Ningún intérprete tiene Whisper instalado."),
                  hint=tr("Indica el python.exe de D:\\Whisper\\.venv en Ajustes › Whisper."),
                  extra={"tried": tried})]


def check_ollama(settings: Settings) -> list[Check]:
    from mis.engines.translator import OllamaClient

    if not is_local_url(settings.ollama_url):
        return [Check("ollama", "Ollama", ERROR, path=settings.ollama_url,
                      message=tr("La dirección no es local; los envíos externos están desactivados."))]
    try:
        client = OllamaClient(settings.ollama_url, timeout=5)
        ver = client.version()
        models = client.models()
    except MISError as exc:
        return [Check("ollama", "Ollama", ERROR, path=settings.ollama_url, message=exc.message, hint=exc.hint)]
    want = settings.ollama_model
    has = want in models or (want + ":latest") in models
    checks = [Check("ollama", "Ollama", OK, ver, settings.ollama_url, tr("{v} modelos instalados", v = len(models)),
                    extra={"models": models})]
    checks.append(Check("ollama_model", tr("Modelo de traducción «{want}»", want = want), OK if has else ERROR,
                        message="" if has else tr("No instalado en Ollama."),
                        hint="" if has else tr("Ejecuta «ollama pull {want}» o elige otro en Ajustes › Traducción.", want = want)))
    am, vm = settings.resolved_analysis_model(), settings.resolved_vision_model()
    if am != want:
        ok = am in models or (am + ":latest") in models
        checks.append(Check("analysis_model", tr("Modelo de análisis «{am}»", am = am), OK if ok else WARN,
                            message="" if ok else tr("No instalado: no se podrán crear resúmenes ni informes."),
                            hint="" if ok else tr("Ejecuta «ollama pull {am}» o elige otro en Ajustes › Análisis.", am = am)))
    if vm in models or (vm + ":latest") in models:
        try:
            caps = client.show(vm).get("capabilities") or []
        except MISError:
            caps = []
        vision = not caps or "vision" in caps
        checks.append(Check("vision_model", tr("Visión «{vm}» (describir capturas)", vm = vm), OK if vision else WARN,
                            message=tr("Puede analizar imágenes en este equipo.") if vision else tr("Este modelo no admite imágenes."),
                            hint="" if vision else tr("Elige un modelo con visión en Ajustes › Análisis (gemma3:4b la tiene).")))
    elif vm != want:
        checks.append(Check("vision_model", tr("Visión «{vm}»", vm = vm), WARN, message=tr("No instalado en Ollama."),
                            hint=tr("Ejecuta «ollama pull {vm}» o elige otro en Ajustes › Análisis.", vm = vm)))
    return checks


def check_catalan_translator(settings: Settings) -> Check:
    from mis.engines import nmt

    name = "Traductor al catalán (Aina)"
    ready = [m for m in nmt.CATALOG.values() if m.tgt == "ca" and nmt.model_ready(m)]
    pref = (settings.translation_engines or {}).get("ca", "auto")
    if pref == "ollama":
        return Check("nmt_ca", name, OK, message=tr("Desactivado: el catalán se traduce con el modelo de Ollama."))
    if pref in nmt.SENTENCE_LLM:  # TranslateGemma o SalamandraTA en Ollama (los libros siguen con Aina o Gemma)
        from mis.engines import llmtrans

        m = llmtrans.model_for(settings, pref)
        books = tr("Aina") if ready else settings.ollama_model
        if llmtrans.is_installed(settings, m):
            return Check("nmt_ca", tr("Traductor al catalán ({label})", label=m.label), OK,
                         message=tr("Subtítulos con {label} en Ollama. Los libros siguen con {v}.", label=m.label,
                                    v=books))
        return Check("nmt_ca", tr("Traductor al catalán ({label})", label=m.label), WARN,
                     message=tr("Elegido, pero {label} no está en Ollama (o Ollama no está en marcha).", label=m.label),
                     hint=tr("Descárgalo en Ajustes › Traducción ({v}).", v=m.size_text))
    if not nmt.package_available():
        return Check("nmt_ca", name, WARN, message=tr("No instalado."), hint=tools.repair_hint())
    if ready:
        return Check("nmt_ca", name, OK, message=tr("Descargado: ") + ", ".join(
            tr("{v}→catalán", v = languages.name(m.src)) for m in ready) + ".")
    return Check("nmt_ca", name, WARN, message=tr("Sin descargar: el catalán se traduce con Gemma (menos fiel)."),
                 hint=tr("Descarga «Inglés → catalán» en Ajustes › Traducción (unos 1,9 GB)."))


def check_speakers() -> Check:
    from mis.engines import speakers, tools

    name = "Identificación de hablantes"
    if not speakers.package_available() and not tools.is_frozen():
        return Check("speakers", name, WARN, message=tr("No instalado."), hint=tools.repair_hint())
    if speakers.models_ready():
        return Check("speakers", name, OK, path=str(speakers.models_dir()), message=tr("Modelos descargados."))
    return Check("speakers", name, WARN, message=tr("Faltan los modelos (solo hacen falta si identificas hablantes)."),
                 hint=tr("Descárgalos en Ajustes › Hablantes (unos {DOWNLOAD_MB} MB).", DOWNLOAD_MB = speakers.DOWNLOAD_MB))


def check_fast_whisper(settings: Settings) -> Check:
    from mis.engines import fastwhisper

    name = "Transcripción rápida (faster-whisper)"
    if not fastwhisper.package_available():
        return Check("faster_whisper", name, WARN, message=tr("No instalado en la aplicación."),
                     hint=tools.repair_hint())
    models = fastwhisper.installed_models(settings)
    model = settings.whisper_model
    if model in models:
        active = settings.whisper_backend in ("auto", "faster-whisper")
        return Check("faster_whisper", name, OK, path=str(fastwhisper.model_path(settings, model)),
                     message=tr("Modelo «{model}» descargado", model = model) + (tr(" · en uso.") if active else tr(" (desactivado en Ajustes).")))
    mb = fastwhisper.DOWNLOAD_MB.get(model, 0)
    return Check("faster_whisper", name, WARN,
                 message=tr("Falta el modelo «{model}»; se usa Whisper normal (más lento).", model = model),
                 hint=f"Descárgalo en Ajustes › Whisper (unos {mb:,} MB desde huggingface.co).".replace(",", "."))


def check_workspace(settings: Settings) -> Check:
    try:
        ws = settings.resolved_workspace()
        probe = ws / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return Check("workspace", tr("Carpeta de trabajo"), OK, path=str(ws))
    except OSError as exc:
        return Check("workspace", tr("Carpeta de trabajo"), ERROR, path=settings.workspace_dir, message=str(exc),
                     hint=tr("Elige otra carpeta en Ajustes › General."))


def check_dictionaries(settings: Settings) -> Check:
    from mis.engines import spelling

    langs = spelling.installed_languages()
    if not settings.spellcheck_translations:
        return Check("dictionaries", tr("Revisión ortográfica"), OK, message=tr("Desactivada en Ajustes › Traducción."))
    if not langs:
        return Check("dictionaries", tr("Revisión ortográfica"), WARN, message=tr("Sin diccionarios instalados."),
                     hint=tools.repair_hint() + tr(" (descarga unos 10 MB de diccionarios de LibreOffice)."))
    from mis.core import languages as L

    return Check("dictionaries", tr("Revisión ortográfica"), OK, message=", ".join(L.name(x) for x in langs),
                 path=str(spelling.dictionaries_dir()))


def privacy_check(settings: Settings) -> Check:
    local = is_local_url(settings.ollama_url)
    return Check(
        "privacy", tr("Privacidad (IA externa)"), OK if local else ERROR,
        message=(tr("Modo local: la transcripción, la traducción, las capturas y los informes no se envían a servicios externos.")
                 if local else tr("Configuración no local detectada.")),
    )


def run_all(settings: Settings) -> list[Check]:
    tools.clear_cache()
    checks: list[Check] = [
        Check("app", tr("Media Intelligence Studio"), OK, __version__, str(Path(sys.executable)),
              tr("Python {v} · {v2} {v3}", v = platform.python_version(), v2 = platform.system(), v3 = platform.release())),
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
