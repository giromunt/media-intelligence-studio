"""Traductores especializados (traducción automática neuronal) en local.

Para el catalán se usan los modelos del **Projecte Aina** (Generalitat de
Catalunya y Barcelona Supercomputing Center), entrenados con unos 30 millones de
frases por par de idiomas. Son traductores dedicados, no modelos de chat: más
fieles, con mejor catalán y mucho más rápidos en CPU que un modelo generalista
de 4B. Se ejecutan con CTranslate2 (el mismo motor que faster-whisper).

Un traductor así trabaja frase a frase y sin contexto, de modo que:

1. Los segmentos de subtítulo se agrupan en frases completas antes de traducir
   (un subtítulo suele cortar la frase por la mitad).
2. La traducción de cada frase se reparte entre sus segmentos en proporción a
   la longitud del original, cortando en pausas (comas) o entre palabras.
3. El glosario se aplica sustituyendo en el original el término por su
   traducción (el modelo la conserva) y se comprueba después; si falta, el
   segmento queda marcado para revisar.

Los modelos (≈1,9 GB cada uno) se descargan **solo cuando el usuario lo pide**,
desde huggingface.co, y se verifican con la suma SHA-256 que publica el propio
repositorio.
"""

from __future__ import annotations
from mis.i18n import tr

import json
import os
import re
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mis.core import languages, paths
from mis.core.cancel import CancelToken
from mis.core.config import Settings, atomic_write_text
from mis.core.download import USER_AGENT, download
from mis.core.errors import CancelledError, DependencyError, MISError
from mis.engines import spelling
from mis.subtitles.model import Segment, SubtitleDocument

ProgressCb = Callable[[float | None, str], None]

SOURCE_HOST = "huggingface.co (projecte-aina)"  # (compatibilidad; cada modelo indica su servidor en .host)
FLAG_GLOSSARY = "glosario"


@dataclass(frozen=True)
class NMTModel:
    src: str
    tgt: str
    repo: str
    approx_mb: int = 1900
    family: str = "Aina"
    kind: str = "hf-ct2"  # hf-ct2: CTranslate2 listo en huggingface.co · opus-zip: Marian original, se convierte aquí
    url: str = ""  # opus-zip: paquete original
    sha256: str = ""
    host: str = "huggingface.co (projecte-aina)"
    license: str = "Apache 2.0"

    @property
    def pair(self) -> str:
        return f"{self.src}-{self.tgt}"

    @property
    def label(self) -> str:
        return f"{self.family} · {languages.name(self.src)} → {languages.name(self.tgt)}"


CATALOG: dict[tuple[str, str], NMTModel] = {
    (m.src, m.tgt): m for m in (
        NMTModel("en", "ca", "projecte-aina/aina-translator-en-ca"),
        NMTModel("es", "ca", "projecte-aina/aina-translator-es-ca"),
        NMTModel("fr", "ca", "projecte-aina/aina-translator-fr-ca"),
        NMTModel("de", "ca", "projecte-aina/aina-translator-de-ca"),
        NMTModel("it", "ca", "projecte-aina/aina-translator-it-ca"),
        NMTModel("pt", "ca", "projecte-aina/aina-translator-pt-ca"),
        NMTModel("ca", "en", "projecte-aina/aina-translator-ca-en"),
        NMTModel("ca", "es", "projecte-aina/aina-translator-ca-es"),
        # OPUS-MT (Universidad de Helsinki): inglés → castellano. Se descarga el modelo original
        # (Marian) del servidor del proyecto y se convierte en este equipo a CTranslate2 int8.
        NMTModel("en", "es", "Helsinki-NLP/opus-mt-tc-big-en-es", approx_mb=865, family="OPUS-MT", kind="opus-zip",
                 url="https://object.pouta.csc.fi/Tatoeba-MT-models/eng-spa/"
                     "opusTCv20210807+bt_transformer-big_2022-03-13.zip",
                 sha256="cd49c94629c84c424b2c310552b9058bf95f531269c91e72fded668b0d5084cf", host="object.pouta.csc.fi (OPUS-MT, Universidad de Helsinki)", license="CC BY 4.0"),
    )
}

NEEDED = ("model.bin", "config.json", "spm.model")  # + vocabulario(s)
SKIP_SUFFIXES = (".params", ".err", ".md", ".gitattributes")


def package_available() -> bool:
    import importlib.util

    if getattr(__import__("sys"), "frozen", False):
        return True
    return all(importlib.util.find_spec(m) is not None for m in ("ctranslate2", "sentencepiece"))


def models_root() -> Path:
    return paths.data_dir() / "models" / "translation"


def model_dir(m: NMTModel) -> Path:
    return models_root() / m.repo.split("/")[-1]


def model_ready(m: NMTModel) -> bool:
    d = model_dir(m)
    vocab = (d / "shared_vocabulary.json").exists() or (d / "source_vocabulary.json").exists() \
        or (d / "shared_vocabulary.txt").exists() or (d / "source_vocabulary.txt").exists()
    spm = (d / "spm.model").is_file() or ((d / "source.spm").is_file() and (d / "target.spm").is_file())
    return (d / "model.bin").is_file() and spm and vocab


def find(src: str | None, tgt: str) -> NMTModel | None:
    return CATALOG.get(((src or "").split("-")[0].lower(), tgt.lower()))


def info(m: NMTModel) -> dict:
    p = model_dir(m) / "source.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------------------
# Descarga (operación externa, solo bajo petición)
# ---------------------------------------------------------------------------


def _api(url: str, timeout: float = 30) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    from mis.core import net

    with net.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def remote_files(m: NMTModel, revision: str = "main") -> tuple[str, list[dict]]:
    """Commit y archivos del repositorio, con su SHA-256 (los grandes, vía LFS)."""
    try:
        data = _api(f"https://huggingface.co/api/models/{m.repo}/revision/{revision}?blobs=true")
    except OSError as exc:
        raise MISError(tr("No se ha podido consultar el modelo {label}.", label = m.label),
                       hint=tr("Comprueba la conexión a Internet."), detail=str(exc)) from exc
    files = []
    for f in data.get("siblings", []):
        name = f.get("rfilename", "")
        if "/" in name or not name or name.endswith(SKIP_SUFFIXES):
            continue
        lfs = f.get("lfs") or {}
        files.append({"name": name, "sha256": lfs.get("sha256"), "size": lfs.get("size") or f.get("size") or 0})
    if not any(f["name"] == "model.bin" for f in files):
        raise MISError(tr("El repositorio de {label} no tiene un modelo CTranslate2.", label = m.label))
    return data.get("sha", revision), files


def _download_opus(m: NMTModel, cancel: CancelToken | None, progress: ProgressCb | None) -> Path:
    """Descarga el modelo OPUS-MT original y lo convierte a CTranslate2 (int8) en este equipo."""
    import shutil
    import zipfile

    dest = model_dir(m)
    tmp = dest.with_name(dest.name + ".descargando")
    shutil.rmtree(tmp, ignore_errors=True)
    raw = tmp / "original"
    raw.mkdir(parents=True, exist_ok=True)
    archive = tmp / "modelo.zip"
    try:
        download(m.url, archive, m.sha256 or None, cancel, progress, m.label, timeout=120)
        from mis.core.download import sha256_file

        archive_sha = sha256_file(archive)
        if progress:
            progress(None, tr("Preparando {label} (un minuto)…", label = m.label))
        try:
            with zipfile.ZipFile(archive) as z:
                for info in z.infolist():
                    name = Path(info.filename).name  # sin carpetas: nada se escribe fuera
                    if info.is_dir() or not name or not name.lower().endswith((".npz", ".yml", ".yaml", ".spm")):
                        continue
                    with z.open(info) as src, open(raw / name, "wb") as out:
                        shutil.copyfileobj(src, out)
        except (zipfile.BadZipFile, OSError) as exc:
            raise MISError(tr("El paquete de {label} está dañado.", label = m.label), detail=str(exc)) from exc
        archive.unlink(missing_ok=True)
        if cancel is not None and cancel.cancelled:
            raise CancelledError()
        out_dir = tmp / "ct2"
        try:
            from ctranslate2.converters import OpusMTConverter

            OpusMTConverter(str(raw)).convert(str(out_dir), quantization="int8", force=True)
        except ImportError as exc:
            raise DependencyError(tr("Falta el componente que prepara el traductor."),
                                  hint=tr("Ejecuta Actualizar.bat o reinstala la aplicación.")) from exc
        except Exception as exc:  # noqa: BLE001 - archivo inesperado, memoria…
            raise MISError(tr("No se ha podido preparar {label}.", label = m.label),
                           hint=tr("Cierra otros programas (necesita unos 2 GB de memoria) y vuelve a intentarlo."),
                           detail=f"{type(exc).__name__}: {exc}") from exc
        for name in ("source.spm", "target.spm"):
            if not (raw / name).is_file():
                raise MISError(tr("El paquete de {label} no trae su tokenizador ({name}).", label = m.label, name = name))
            shutil.copy2(raw / name, out_dir / name)
        atomic_write_text(out_dir / "source.json", json.dumps(
            {"repo": m.repo, "revision": Path(m.url).name, "archive_sha256": archive_sha,
             "converted": "ctranslate2 int8"}, indent=1))
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        out_dir.replace(dest)
        return dest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def download_model(m: NMTModel, cancel: CancelToken | None = None, progress: ProgressCb | None = None) -> Path:
    if m.kind == "opus-zip":
        return _download_opus(m, cancel, progress)
    sha, files = remote_files(m)
    dest = model_dir(m)
    tmp = dest.with_name(dest.name + ".descargando")
    tmp.mkdir(parents=True, exist_ok=True)
    total = sum(int(f["size"] or 0) for f in files) or 1
    done = 0
    for f in sorted(files, key=lambda x: x["size"] or 0):
        url = f"https://huggingface.co/{m.repo}/resolve/{sha}/{f['name']}"

        def prog(frac, text, base=done, size=int(f["size"] or 0)):
            if progress:
                got = base + (frac or 0) * size
                progress(got / total, f"Descargando {m.label} · {got / 1e6:,.0f} de {total / 1e6:,.0f} MB".replace(",", "."))

        target = tmp / f["name"]
        if not (target.exists() and f["sha256"] is None and target.stat().st_size == f["size"]):
            download(url, target, f["sha256"], cancel, prog, f["name"], timeout=120)
        done += int(f["size"] or 0)
    atomic_write_text(tmp / "source.json", json.dumps({"repo": m.repo, "revision": sha}, indent=1))
    if not all((tmp / n).is_file() for n in NEEDED):
        raise MISError(tr("La descarga de {label} está incompleta.", label = m.label))
    import shutil

    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    tmp.replace(dest)
    return dest


# ---------------------------------------------------------------------------
# Agrupar en frases y repartir
# ---------------------------------------------------------------------------

_END = re.compile(r"[.!?…]['\")»”]*$")


def sentence_groups(segs: list[Segment], max_chars: int = 400, max_gap: float = 1.5) -> list[list[int]]:
    """Índices de segmentos que forman frases completas."""
    groups: list[list[int]] = []
    cur: list[int] = []
    size = 0
    for i, s in enumerate(segs):
        text = " ".join(s.text.split())
        if cur:
            gap = s.start - segs[cur[-1]].end
            if gap > max_gap or size + len(text) > max_chars:
                groups.append(cur)
                cur, size = [], 0
        cur.append(i)
        size += len(text) + 1
        if _END.search(text):
            groups.append(cur)
            cur, size = [], 0
    if cur:
        groups.append(cur)
    return groups


def split_proportional(text: str, weights: list[int]) -> list[str]:
    """Reparte ``text`` en ``len(weights)`` trozos proporcionales, cortando en pausas o entre palabras."""
    n = len(weights)
    words = text.split()
    if n <= 1 or not words:
        return [text.strip()] + [""] * (n - 1) if n else []
    if len(words) < n:
        return words + [""] * (n - len(words))
    total = sum(max(1, w) for w in weights)
    # Posición de corte ideal (en caracteres) tras cada trozo salvo el último
    lengths = [len(w) + 1 for w in words]
    cum = []
    acc = 0
    for L in lengths:
        acc += L
        cum.append(acc)
    full = cum[-1]
    cuts: list[int] = []
    run = 0
    prev = 0
    for k in range(n - 1):
        run += max(1, weights[k])
        ideal = full * run / total
        best, best_score = None, None
        lo = prev + 1  # al menos una palabra por trozo
        hi = len(words) - (n - 1 - k)
        for j in range(lo, hi + 1):  # cortar después de la palabra j-1
            dist = abs(cum[j - 1] - ideal) / full
            pause = words[j - 1][-1:] in ",;:—" or words[j - 1][-1:] in ".!?…"
            score = dist - (0.08 if pause else 0)  # preferir pausas a menos de ~8 % del punto ideal
            if best_score is None or score < best_score:
                best, best_score = j, score
        cuts.append(best)
        prev = best
    parts, start = [], 0
    for c in cuts + [len(words)]:
        parts.append(" ".join(words[start:c]))
        start = c
    return parts


# ---------------------------------------------------------------------------
# Traductor
# ---------------------------------------------------------------------------

_CACHE: dict[str, tuple] = {}
_LOCK = threading.Lock()


def _load(m: NMTModel, threads: int = 0):
    """Modelo y tokenizador en memoria (int8: ~4 veces menos RAM que el original)."""
    key = str(model_dir(m))
    with _LOCK:
        if key not in _CACHE:
            try:
                import ctranslate2
                import sentencepiece as spm
            except ImportError as exc:
                raise DependencyError(tr("Falta el componente de traducción especializada."),
                                      hint=tr("Ejecuta Actualizar.bat o reinstala la aplicación.")) from exc
            threads = threads or max(1, min(8, (os.cpu_count() or 2) - 1))
            try:
                ct2 = ctranslate2.Translator(key, device="cpu", compute_type="int8", intra_threads=threads)
            except (RuntimeError, ValueError) as exc:
                raise MISError(tr("No se ha podido cargar el traductor {label}.", label = m.label),
                               hint=tr("Vuelve a descargarlo en Ajustes › Traducción."), detail=str(exc)) from exc
            d = model_dir(m)
            if (d / "spm.model").is_file():
                sp_src = sp_tgt = spm.SentencePieceProcessor(model_file=str(d / "spm.model"))
            else:  # OPUS-MT: un tokenizador por idioma
                sp_src = spm.SentencePieceProcessor(model_file=str(d / "source.spm"))
                sp_tgt = spm.SentencePieceProcessor(model_file=str(d / "target.spm"))
            _CACHE.clear()  # un modelo a la vez (memoria)
            _CACHE[key] = (ct2, sp_src, sp_tgt)
        return _CACHE[key]


def _term_re(term: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", re.IGNORECASE)


class NMTTranslator:
    """Misma interfaz que :class:`mis.engines.translator.Translator`."""

    engine = "nmt"

    def __init__(self, settings: Settings, model: NMTModel) -> None:
        self.settings = settings
        self.model = model
        self.spell_stats: dict = {"checked": False, "fixed": 0, "flagged": 0}

    def check_ready(self, _model: str | None = None) -> None:
        if not package_available():
            raise DependencyError(tr("Falta el componente de traducción especializada."),
                                  hint=tr("Ejecuta Actualizar.bat o reinstala la aplicación."))
        if not model_ready(self.model):
            raise DependencyError(tr("Falta el traductor {label}.", label = self.model.label),
                                  hint=tr("Descárgalo en Ajustes › Traducción o elige Gemma para este idioma."))

    def translate_texts(self, texts: list[str], cancel: CancelToken | None = None,
                        progress: ProgressCb | None = None, batch: int = 16) -> list[str]:
        loaded = _load(self.model)
        ct2, sp, sp_out = loaded[0], loaded[1], loaded[-1]
        out: list[str] = []
        for start in range(0, len(texts), batch):
            if cancel is not None and cancel.cancelled:
                raise CancelledError()
            chunk = texts[start:start + batch]
            toks = [sp.encode(t, out_type=str) if t.strip() else [] for t in chunk]
            idx = [k for k, t in enumerate(toks) if t]
            res = ct2.translate_batch([toks[k] for k in idx], beam_size=4, max_decoding_length=512,
                                     max_batch_size=batch) if idx else []
            got = [""] * len(chunk)
            for k, r in zip(idx, res):
                got[k] = " ".join(sp_out.decode(r.hypotheses[0]).replace("\u2047", " ").split())  # ⁇ = símbolo desconocido
            out += got
            if progress:
                progress(min(1.0, (start + len(chunk)) / max(1, len(texts))), tr("Traduciendo"))
        return out

    def translate(self, doc: SubtitleDocument, cfg, cancel: CancelToken | None = None,
                  progress: ProgressCb | None = None, on_log: Callable[[str], None] | None = None) -> SubtitleDocument:
        segs = doc.segments
        groups = sentence_groups(segs)
        glossary = list(cfg.glossary or [])
        sources = []
        for g in groups:
            text = " ".join(" ".join(segs[i].text.split()) for i in g)
            for a, b in glossary:  # el traductor conserva la palabra ya traducida
                text = _term_re(a).sub(b, text)
            sources.append(text)
        if on_log:
            on_log(tr("{label}: {v} segmentos agrupados en {v2} frases.", label = self.model.label, v = len(segs), v2 = len(groups)))
        translated = self.translate_texts(sources, cancel, progress)
        out = assemble(segs, groups, translated, glossary, cfg)
        self.spell_stats = out.meta.pop("_spell")
        out.meta.update({"engine": "nmt", "model": self.model.repo, "revision": info(self.model).get("revision"),
                         "source_language": cfg.source_lang, "groups": len(groups)})
        return out


def assemble(segs: list[Segment], groups: list[list[int]], translated: list[str], glossary, cfg) -> SubtitleDocument:
    """Reparte la traducción de cada frase entre sus segmentos y marca lo que hay que revisar.

    Común a Aina y a los traductores de frase de Ollama (``llmtrans``), para que todos
    reciban y devuelvan lo mismo. ``meta["_spell"]`` lleva el resumen de la ortografía.
    """
    out_texts: list[str] = [""] * len(segs)
    flags: list[list[str]] = [[] for _ in segs]
    from mis.engines.translator import quality_flags, spelling_flag

    for g, tgt in zip(groups, translated):
        parts = split_proportional(tgt, [len(segs[i].text.strip()) for i in g])
        for i, part in zip(g, parts):
            out_texts[i] = part
        src_group = " ".join(segs[i].text for i in g)
        missing = [b for a, b in glossary if _term_re(a).search(src_group) and not _term_re(b).search(tgt)]
        for i in g:
            f = quality_flags(segs[i].text, out_texts[i]) if len(g) == 1 else (
                ["vacío"] if not out_texts[i].strip() else [])
            if missing:
                f.append(f"{FLAG_GLOSSARY}: " + ", ".join(missing[:3]))
            flags[i] = f
        if len(g) > 1:  # cifras: se comprueban en la frase completa
            from mis.engines.translator import FLAG_NUMBERS, _numbers

            if _numbers(src_group) != _numbers(tgt):
                flags[g[0]].append(FLAG_NUMBERS)
    checked = cfg.spellcheck and spelling.available(cfg.target_lang)
    stats = {"checked": checked, "fixed": 0, "flagged": 0}
    if checked:
        protected = [b for _a, b in glossary]
        for i, text in enumerate(out_texts):
            issues = spelling.check(text, cfg.target_lang, segs[i].text, protected, suggest=False)
            if issues:
                flags[i].append(spelling_flag([x.word for x in issues]))
                stats["flagged"] += 1
    new = [Segment(s.start, s.end, t, f) for s, t, f in zip(segs, out_texts, flags)]
    return SubtitleDocument(new, cfg.target_lang, {"_spell": stats})


# ---------------------------------------------------------------------------
# Elección del motor
# ---------------------------------------------------------------------------

ENGINE_AUTO, ENGINE_NMT, ENGINE_LLM = "auto", "nmt", "ollama"
ENGINE_TGEMMA, ENGINE_SALAMANDRA = "translategemma", "salamandrata"  # traductores de frase en Ollama (v0.13)
SENTENCE_LLM = (ENGINE_TGEMMA, ENGINE_SALAMANDRA)


def choose(settings: Settings, src: str | None, tgt: str, books: bool = False):
    """Motor para traducir de ``src`` a ``tgt``.

    Devuelve ``("nmt", modelo)``, ``("ollama", None)`` o, si se ha elegido uno de los
    traductores de frase de Ollama, ``("translategemma" | "salamandrata", LLMModel)``.
    Los libros no usan estos últimos (``books=True``): siguen con Aina o Gemma como si
    estuviera en «Automático», sin fallar.
    """
    pref = (settings.translation_engines or {}).get(tgt, ENGINE_AUTO)
    if pref in SENTENCE_LLM:
        from mis.engines import llmtrans

        if not books and tgt in llmtrans.TARGETS:
            return pref, llmtrans.model_for(settings, pref)
        pref = ENGINE_AUTO
    m = find(src, tgt)
    if pref == ENGINE_LLM or m is None:
        return ENGINE_LLM, None
    if pref == ENGINE_NMT:
        return ENGINE_NMT, m  # si falta el modelo, check_ready lo explica
    return (ENGINE_NMT, m) if model_ready(m) and package_available() else (ENGINE_LLM, None)
