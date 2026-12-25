"""Traductores de frase con modelos de traducción en Ollama: TranslateGemma y SalamandraTA.

Son opciones para el catalán que se pueden comparar con Aina; «Automático» sigue
usando Aina (decisión 35 de ``docs/ARCHITECTURE.md``).

Reciben exactamente lo mismo que Aina: los segmentos agrupados en frases con
``nmt.sentence_groups``, **una petición por frase** (sin JSON ni lotes, que estos
modelos no siguen) y la traducción repartida con ``nmt.split_proportional``.
Temperatura 0.

* **TranslateGemma** (Google, condiciones de uso de Gemma): ``translategemma:4b`` de
  la biblioteca de Ollama, o ``translategemma:12b`` si el equipo tiene más de 16 GB.
  Formato de la ficha de Ollama: un único mensaje de usuario, sin mensaje de sistema,
  con dos líneas en blanco antes del texto. El glosario se aplica como en Aina.
* **SalamandraTA 7B v3** (BSC, GPL-3.0): el GGUF oficial Q4_K_M. Ollama no reconoce
  su plantilla de chat (usa ``{{ .Prompt }}``), así que se crea en Ollama con la
  plantilla ChatML de la ficha. Glosario con su propia plantilla de terminología.

Todo se hace contra Ollama en este equipo (``ensure_local_ai_endpoint``). Los modelos
se descargan solo cuando el usuario lo pide y no van en el instalador.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis.core import paths
from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.errors import CancelledError, DependencyError, MISError, TranslationError
from mis.core.netpolicy import ensure_local_ai_endpoint
from mis.engines import nmt
from mis.i18n import tr
from mis.subtitles.model import SubtitleDocument

ProgressCb = Callable[[float | None, str], None]

ENGINE_TGEMMA = "translategemma"
ENGINE_SALAMANDRA = "salamandrata"

LANG_NAMES = {"en": "English", "es": "Spanish", "ca": "Catalan", "fr": "French", "de": "German",
              "it": "Italian", "pt": "Portuguese", "gl": "Galician", "eu": "Basque", "nl": "Dutch"}

SALAMANDRA_URL = ("https://huggingface.co/BSC-LT/salamandraTA-7B-instruct-GGUF/resolve/main/"
                  "salamandraTA_7B_v3_q4_k_m.gguf")
SALAMANDRA_FILE = "salamandraTA_7B_v3_q4_k_m.gguf"
SALAMANDRA_SHA256 = "765c606cce9eab94358e1f334900bfd7e3b85ab96c6eb9bb841316740a855d51"  # comprobado en la CI
SALAMANDRA_BYTES = 4_850_334_784
SALAMANDRA_TAG = "salamandrata-7b-v3:q4_k_m"
# Plantilla ChatML de la ficha de BSC-LT/salamandraTA-7b-instruct (un mensaje de usuario).
CHATML = ("{{- range .Messages }}<|im_start|>{{ .Role }}\n{{ .Content }}<|im_end|>\n"
          "{{ end }}<|im_start|>assistant\n")


@dataclass(frozen=True)
class LLMModel:
    engine: str  # translategemma | salamandrata
    tag: str  # nombre en Ollama
    label: str
    size_bytes: int
    license: str
    min_ram_gb: float = 0  # 12b: solo con más de 16 GB

    @property
    def size_text(self) -> str:
        return tr("{v} GB", v=f"{self.size_bytes / 1e9:.1f}".replace(".", ","))


TGEMMA_4B = LLMModel(ENGINE_TGEMMA, "translategemma:4b", "TranslateGemma 4B", 3_300_000_000,
                     "Gemma Terms of Use")
TGEMMA_12B = LLMModel(ENGINE_TGEMMA, "translategemma:12b", "TranslateGemma 12B", 8_100_000_000,
                      "Gemma Terms of Use", min_ram_gb=16)
SALAMANDRA = LLMModel(ENGINE_SALAMANDRA, SALAMANDRA_TAG, "SalamandraTA 7B", SALAMANDRA_BYTES, "GPL-3.0")
MODELS = {m.tag: m for m in (TGEMMA_4B, TGEMMA_12B, SALAMANDRA)}
TARGETS = {"ca"}  # idiomas de destino en los que se ofrecen (ambos traducen más, pero se comparan con Aina)


# ---------------------------------------------------------------------------
# Equipo
# ---------------------------------------------------------------------------

def total_ram_gb() -> float:
    """Memoria física del equipo en GB (0 si no se puede saber)."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            ms = _MS()
            ms.dwLength = ctypes.sizeof(_MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                return ms.ullTotalPhys / 1024 ** 3
            return 0.0
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except (OSError, ValueError, AttributeError):
        return 0.0


def tgemma_choices(ram_gb: float | None = None) -> list[LLMModel]:
    """4B siempre; 12B solo si el equipo tiene más de 16 GB (se mide, no se supone)."""
    ram = total_ram_gb() if ram_gb is None else ram_gb
    return [TGEMMA_4B] + ([TGEMMA_12B] if ram > TGEMMA_12B.min_ram_gb + 0.5 else [])


def model_for(settings: Settings, engine: str) -> LLMModel:
    if engine == ENGINE_SALAMANDRA:
        return SALAMANDRA
    tag = settings.translategemma_model or TGEMMA_4B.tag
    m = MODELS.get(tag, TGEMMA_4B)
    return m if m in tgemma_choices() else TGEMMA_4B


# ---------------------------------------------------------------------------
# Peticiones
# ---------------------------------------------------------------------------

def lang_name(code: str | None) -> str:
    code = (code or "en").split("-")[0].lower()
    return LANG_NAMES.get(code, code)


def translategemma_prompt(text: str, src: str | None, tgt: str) -> str:
    """Formato de https://ollama.com/library/translategemma:4b, copiado de la ficha."""
    s, t = lang_name(src), lang_name(tgt)
    sc, tc = (src or "en").split("-")[0].lower(), tgt.split("-")[0].lower()
    return (
        f"You are a professional {s} ({sc}) to {t} ({tc}) translator. "
        f"Your goal is to accurately convey the meaning and nuances of the original {s} text "
        f"while adhering to {t} grammar, vocabulary, and cultural sensitivities.\n"
        f"Produce only the {t} translation, without any additional explanations or commentary. "
        f"Please translate the following {s} text into {t}:\n\n\n{text}"
    )


def salamandra_prompt(text: str, src: str | None, tgt: str, terms: list[tuple[str, str]] | None = None) -> str:
    """Formatos de la ficha de BSC-LT/salamandraTA-7b-instruct (frase y terminología)."""
    s, t = lang_name(src), lang_name(tgt)
    if terms:
        lines = "\n".join(f"- {a} -> {b}" for a, b in terms)
        return (f"Please translate the following {s} text to {t} while respecting the glossary entries."
                f"\n\n\nRequired Terminology:\n\n{lines}\n\nSource Text: {text}")
    return f"Translate the following text from {s} into {t}.\n{s}: {text} \n{t}:"


def clean(text: str, tgt: str) -> str:
    """Una línea, sin comillas que envuelvan ni el prefijo «Catalan:» si el modelo lo repite."""
    t = " ".join((text or "").replace("<|im_end|>", " ").split())
    for prefix in (f"{lang_name(tgt)}:", "Català:", "Catalan translation:", "Translation:"):
        if t.lower().startswith(prefix.lower()):
            t = t[len(prefix):].strip()
    if len(t) > 1 and t[0] in "\"'«“" and t[-1] in "\"'»”":
        t = t[1:-1].strip()
    return t


class Ollama:
    """Lo justo de la API de Ollama para estos modelos (solo en este equipo, sin proxies)."""

    def __init__(self, base_url: str, timeout: float = 900) -> None:
        ensure_local_ai_endpoint(base_url)
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _open(self, path: str, payload: dict | None = None, data: bytes | None = None, timeout: float | None = None,
              method: str | None = None):
        url = self.base + path
        ensure_local_ai_endpoint(url)
        body = data if data is not None else (json.dumps(payload).encode() if payload is not None else None)
        req = urllib.request.Request(url, data=body, method=method or ("POST" if body is not None else "GET"))
        req.add_header("Content-Type", "application/json" if data is None else "application/octet-stream")
        try:
            return self._opener.open(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            if exc.code == 404 and "not found" in detail.lower():
                raise DependencyError(tr("El modelo no está instalado en Ollama."),
                                      hint=tr("Descárgalo en Ajustes › Traducción."), detail=detail) from exc
            raise TranslationError(tr("Ollama ha devuelto un error."), detail=f"HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise DependencyError(tr("No se puede contactar con Ollama."),
                                  hint=tr("Abre Ollama (debe estar en ejecución) y comprueba la dirección en "
                                          "Ajustes › Traducción."), detail=str(exc)) from exc

    def json(self, path: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        with self._open(path, payload, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")

    def tags(self) -> list[dict]:
        return self.json("/api/tags", timeout=10).get("models", [])

    def installed(self, tag: str) -> dict | None:
        want = tag if ":" in tag else tag + ":latest"
        for m in self.tags():
            if m.get("name") in (tag, want) or m.get("model") in (tag, want):
                return m
        return None

    def digest(self, tag: str) -> str:
        m = self.installed(tag)
        return (m or {}).get("digest", "")

    def chat(self, tag: str, prompt: str) -> str:
        r = self.json("/api/chat", {
            "model": tag, "stream": False, "keep_alive": "10m",
            "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 512},
        })
        return (r.get("message") or {}).get("content", "")

    def processor(self, tag: str) -> str:
        """«GPU», «CPU» o «CPU/GPU» según dónde ha cargado Ollama el modelo (``/api/ps``)."""
        try:
            for m in self.json("/api/ps", timeout=10).get("models", []):
                if m.get("name") == tag or m.get("model") == tag:
                    size, vram = int(m.get("size") or 0), int(m.get("size_vram") or 0)
                    if not vram:
                        return "CPU"
                    return "GPU" if vram >= size * 0.95 else "CPU/GPU"
        except MISError:
            pass
        return ""

    def unload(self, tag: str) -> None:
        """Saca el modelo de la memoria (antes de cargar otro)."""
        try:
            self.json("/api/generate", {"model": tag, "keep_alive": 0}, timeout=60)
        except MISError:
            pass

    def pull(self, tag: str, cancel: CancelToken | None = None, progress: ProgressCb | None = None) -> None:
        """``ollama pull`` por la API, con progreso y cancelable (sin PowerShell)."""
        with self._open("/api/pull", {"model": tag, "stream": True}, timeout=3600) as r:
            for line in r:
                if cancel is not None and cancel.cancelled:
                    raise CancelledError()
                if not line.strip():
                    continue
                ev = json.loads(line)
                if ev.get("error"):
                    raise TranslationError(tr("Ollama no ha podido descargar el modelo."), detail=ev["error"])
                total, done = ev.get("total") or 0, ev.get("completed") or 0
                if progress:
                    progress(done / total if total else None,
                             tr("Descargando {v}: {v2} de {v3} MB", v=tag, v2=done // 1_000_000,
                                v3=total // 1_000_000) if total else ev.get("status", ""))

    def create_from_gguf(self, tag: str, gguf: Path, digest: str, template: str, stop: list[str],
                         cancel: CancelToken | None = None, progress: ProgressCb | None = None) -> None:
        """Crea un modelo de Ollama a partir de un GGUF local (sube el archivo y lo registra)."""
        blob = f"sha256:{digest}"
        try:
            with self._open(f"/api/blobs/{blob}", method="HEAD", timeout=30):
                exists = True
        except MISError:
            exists = False
        if not exists:
            if progress:
                progress(None, tr("Pasando el modelo a Ollama…"))
            size = gguf.stat().st_size
            with open(gguf, "rb") as fh:
                req = urllib.request.Request(self.base + f"/api/blobs/{blob}", data=fh, method="POST")
                req.add_header("Content-Length", str(size))
                req.add_header("Content-Type", "application/octet-stream")
                try:
                    self._opener.open(req, timeout=3600).close()
                except urllib.error.HTTPError as exc:
                    raise TranslationError(tr("Ollama no ha aceptado el modelo."),
                                           detail=f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')}") from exc
        if cancel is not None and cancel.cancelled:
            raise CancelledError()
        with self._open("/api/create", {"model": tag, "files": {gguf.name: blob}, "template": template,
                                        "parameters": {"stop": stop, "temperature": 0}, "stream": True},
                        timeout=3600) as r:
            for line in r:
                if line.strip():
                    ev = json.loads(line)
                    if ev.get("error"):
                        raise TranslationError(tr("Ollama no ha podido crear el modelo."), detail=ev["error"])
                    if progress and ev.get("status"):
                        progress(None, ev["status"])


# ---------------------------------------------------------------------------
# Descarga
# ---------------------------------------------------------------------------

def gguf_dir() -> Path:
    return paths.data_dir() / "models" / "gguf"


def is_installed(settings: Settings, m: LLMModel) -> bool:
    try:
        return Ollama(settings.ollama_url, timeout=10).installed(m.tag) is not None
    except MISError:
        return False


def download_model(settings: Settings, m: LLMModel, cancel: CancelToken | None = None,
                   progress: ProgressCb | None = None) -> None:
    """Descarga el modelo a Ollama. TranslateGemma: ``pull``. SalamandraTA: GGUF oficial + ChatML."""
    client = Ollama(settings.ollama_url, timeout=3600)
    client.json("/api/version", timeout=10)  # Ollama en marcha
    if m.engine == ENGINE_TGEMMA:
        client.pull(m.tag, cancel, progress)
        return
    from mis.core.download import download

    dest = gguf_dir() / SALAMANDRA_FILE
    if not dest.is_file():
        download(SALAMANDRA_URL, dest, sha256=SALAMANDRA_SHA256, cancel=cancel, progress=progress,
                 label=m.label, timeout=120)
    client.create_from_gguf(m.tag, dest, SALAMANDRA_SHA256, CHATML, ["<|im_end|>"], cancel, progress)
    if client.installed(m.tag):
        dest.unlink(missing_ok=True)  # Ollama guarda su propia copia: no ocupar el disco dos veces


# ---------------------------------------------------------------------------
# Traductor
# ---------------------------------------------------------------------------

class LLMSentenceTranslator:
    """Misma interfaz que :class:`nmt.NMTTranslator`."""

    def __init__(self, settings: Settings, model: LLMModel, client: Ollama | None = None) -> None:
        self.settings = settings
        self.model = model
        self.engine = model.engine
        self.client = client or Ollama(settings.ollama_url, timeout=max(600, settings.translation_timeout_s))
        self.spell_stats: dict = {"checked": False, "fixed": 0, "flagged": 0}
        self.stats: dict = {}  # tiempo sin carga, carga y procesador (para comparar)

    @property
    def label(self) -> str:
        return self.model.label

    def check_ready(self, _model: str | None = None) -> None:
        if self.client.installed(self.model.tag) is None:
            raise DependencyError(tr("Falta el modelo {label} en Ollama.", label=self.model.label),
                                  hint=tr("Descárgalo en Ajustes › Traducción."))

    def digest(self) -> str:
        try:
            return self.client.digest(self.model.tag)
        except MISError:
            return ""

    def _prompt(self, text: str, src: str | None, tgt: str, terms: list[tuple[str, str]]) -> str:
        if self.engine == ENGINE_SALAMANDRA:
            return salamandra_prompt(text, src, tgt, terms)
        return translategemma_prompt(text, src, tgt)

    def translate_texts(self, texts: list[str], src: str | None, tgt: str,
                        terms: list[list[tuple[str, str]]] | None = None, cancel: CancelToken | None = None,
                        progress: ProgressCb | None = None) -> list[str]:
        t0 = time.monotonic()
        self.client.chat(self.model.tag, self._prompt("Hello.", src, tgt, []))  # carga (no cuenta en el tiempo)
        load = time.monotonic() - t0
        out: list[str] = []
        t0 = time.monotonic()
        for k, text in enumerate(texts):
            if cancel is not None and cancel.cancelled:
                raise CancelledError()
            from mis.core import pause

            pause.wait_if_paused(cancel)
            got = clean(self.client.chat(self.model.tag, self._prompt(text, src, tgt, (terms or [[]] * len(texts))[k])),
                        tgt) if text.strip() else ""
            out.append(got)
            if progress:
                progress((k + 1) / max(1, len(texts)), tr("Traduciendo con {label}", label=self.model.label))
        self.stats = {"secs": time.monotonic() - t0, "load": load, "processor": self.client.processor(self.model.tag)}
        return out

    def translate(self, doc: SubtitleDocument, cfg, cancel: CancelToken | None = None,
                  progress: ProgressCb | None = None, on_log: Callable[[str], None] | None = None) -> SubtitleDocument:
        segs = doc.segments
        groups = nmt.sentence_groups(segs)
        glossary = list(cfg.glossary or [])
        sources, terms = [], []
        for g in groups:
            text = " ".join(" ".join(segs[i].text.split()) for i in g)
            present = [(a, b) for a, b in glossary if nmt._term_re(a).search(text)]
            if self.engine == ENGINE_TGEMMA:  # como en Aina: el modelo conserva la palabra ya traducida
                for a, b in present:
                    text = nmt._term_re(a).sub(b, text)
                present = []
            sources.append(text)
            terms.append(present)  # SalamandraTA: plantilla de terminología de su ficha
        if on_log:
            on_log(tr("{label}: {v} segmentos agrupados en {v2} frases.", label=self.model.label, v=len(segs),
                      v2=len(groups)))
        translated = self.translate_texts(sources, cfg.source_lang, cfg.target_lang, terms, cancel, progress)
        new = nmt.assemble(segs, groups, translated, glossary, cfg)
        self.spell_stats = new.meta.pop("_spell", self.spell_stats)
        new.meta.update({"engine": self.engine, "model": self.model.tag, "digest": self.digest(),
                         "source_language": cfg.source_lang, "groups": len(groups)})
        return new

    def unload(self) -> None:
        self.client.unload(self.model.tag)


__all__ = ["ENGINE_TGEMMA", "ENGINE_SALAMANDRA", "LLMModel", "LLMSentenceTranslator", "MODELS", "Ollama",
           "SALAMANDRA", "TGEMMA_4B", "TGEMMA_12B", "TARGETS", "download_model", "is_installed", "model_for",
           "salamandra_prompt", "tgemma_choices", "total_ram_gb", "translategemma_prompt"]
