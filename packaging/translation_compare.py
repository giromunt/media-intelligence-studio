"""Comparación de motores de traducción inglés → catalán (se ejecuta en la CI, no en el PC).

Traduce los 12 subtítulos de ``translation_sample.py`` con:

* Aina (CTranslate2, el motor actual de «Automático»),
* TranslateGemma 4B en Ollama (``translategemma:4b``), con el formato de la ficha de Ollama,
* SalamandraTA 7B v3 (GGUF oficial Q4_K_M) en llama.cpp y en Ollama, el mismo archivo.

Todos reciben lo mismo que Aina: las frases agrupadas con ``sentence_groups``, una
petición por grupo, y el resultado repartido con ``split_proportional``. Temperatura 0.
El tiempo se mide sin la carga del modelo (se hace una petición de calentamiento antes).

Uso (lo prepara el flujo ``translation-compare.yml``)::

    python packaging/translation_compare.py --ollama http://127.0.0.1:11434 \
        --llamacpp http://127.0.0.1:8080 --salamandra-ollama salamandrata-gguf
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from translation_sample import LINES  # noqa: E402

from mis.core.config import Settings  # noqa: E402
from mis.engines import nmt  # noqa: E402
from mis.subtitles.model import Segment  # noqa: E402

SRC, TGT = "English", "Catalan"
SRC_CODE, TGT_CODE = "en", "ca"


def translategemma_prompt(text: str) -> str:
    """Formato de https://ollama.com/library/translategemma:4b (un único mensaje de usuario)."""
    return (
        f"You are a professional {SRC} ({SRC_CODE}) to {TGT} ({TGT_CODE}) translator. "
        f"Your goal is to accurately convey the meaning and nuances of the original {SRC} text "
        f"while adhering to {TGT} grammar, vocabulary, and cultural sensitivities.\n"
        f"Produce only the {TGT} translation, without any additional explanations or commentary. "
        f"Please translate the following {SRC} text into {TGT}:\n\n\n{text}"
    )


def salamandra_prompt(text: str) -> str:
    """Formato de la ficha de BSC-LT/salamandraTA-7b-instruct (traducción de frase)."""
    return f"Translate the following text from {SRC} into {TGT}.\n{SRC}: {text} \n{TGT}:"


def _post(url: str, payload: dict, timeout: float = 900) -> dict:
    req = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def ollama_chat(base: str, model: str, prompt: str) -> str:
    r = _post(f"{base}/api/chat", {
        "model": model, "stream": False, "keep_alive": "10m",
        "messages": [{"role": "user", "content": prompt}],
        "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 400},
    })
    return r["message"]["content"]


def llamacpp_chat(base: str, prompt: str) -> str:
    r = _post(f"{base}/v1/chat/completions", {
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0, "max_tokens": 400,
    })
    return r["choices"][0]["message"]["content"]


def clean(text: str) -> str:
    """Una línea, sin comillas ni prefijo «Catalan:» si el modelo lo repite."""
    t = " ".join((text or "").split())
    for prefix in (f"{TGT}:", "Català:", "Catalan translation:"):
        if t.lower().startswith(prefix.lower()):
            t = t[len(prefix):].strip()
    if len(t) > 1 and t[0] == t[-1] and t[0] in "\"'«“":
        t = t[1:-1].strip()
    return t


def run_llm(name: str, call, prompt_fn, groups_text: list[str]) -> dict:
    t = time.time()
    call(prompt_fn("Hello, how are you?"))  # carga del modelo + calentamiento
    load = time.time() - t
    outs, t = [], time.time()
    for text in groups_text:
        outs.append(clean(call(prompt_fn(text))))
    secs = time.time() - t
    print(f"{name}: carga {load:.1f} s · traducción {secs:.1f} s", flush=True)
    return {"name": name, "load": load, "secs": secs, "groups": outs}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--llamacpp", default="")
    ap.add_argument("--translategemma", default="translategemma:4b")
    ap.add_argument("--salamandra-ollama", default="")
    ap.add_argument("--salamandra-ollama-chatml", default="")
    ap.add_argument("--out", default="translation-compare.md")
    a = ap.parse_args()

    segs = [Segment(s, e, t) for s, e, t in LINES]
    groups = nmt.sentence_groups(segs)
    texts = [" ".join(" ".join(segs[i].text.split()) for i in g) for g in groups]
    print(f"{len(segs)} subtítulos en {len(groups)} frases", flush=True)

    results = []
    # Aina: mismas frases, mismo traductor que la aplicación
    m = nmt.find("en", "ca")
    if not nmt.model_ready(m):
        nmt.download_model(m)
    tr_ = nmt.NMTTranslator(Settings(), m)
    t = time.time()
    tr_.translate_texts(["Hello, how are you?"])
    load = time.time() - t
    t = time.time()
    aina = tr_.translate_texts(texts)
    results.append({"name": "Aina", "load": load, "secs": time.time() - t, "groups": aina})
    print(f"Aina: carga {load:.1f} s · traducción {results[-1]['secs']:.1f} s", flush=True)

    results.append(run_llm("TranslateGemma 4B (Ollama)",
                           lambda p: ollama_chat(a.ollama, a.translategemma, p), translategemma_prompt, texts))
    _post(f"{a.ollama}/api/generate", {"model": a.translategemma, "keep_alive": 0})  # sale de memoria
    if a.llamacpp:
        results.append(run_llm("SalamandraTA 7B (llama.cpp)", lambda p: llamacpp_chat(a.llamacpp, p),
                               salamandra_prompt, texts))
    if a.salamandra_ollama:
        results.append(run_llm("SalamandraTA 7B (Ollama, plantilla del GGUF)",
                               lambda p: ollama_chat(a.ollama, a.salamandra_ollama, p), salamandra_prompt, texts))
        _post(f"{a.ollama}/api/generate", {"model": a.salamandra_ollama, "keep_alive": 0})
    if a.salamandra_ollama_chatml:
        results.append(run_llm("SalamandraTA 7B (Ollama, ChatML a mano)",
                               lambda p: ollama_chat(a.ollama, a.salamandra_ollama_chatml, p), salamandra_prompt,
                               texts))

    # Por subtítulo, repartido como en la aplicación
    per_seg = {}
    for r in results:
        rows = [""] * len(segs)
        for g, tgt in zip(groups, r["groups"]):
            for i, part in zip(g, nmt.split_proportional(tgt, [len(segs[i].text.strip()) for i in g])):
                rows[i] = part
        per_seg[r["name"]] = rows

    def cell(s: str) -> str:
        return s.replace("|", "\\|") or "—"

    names = [r["name"] for r in results]
    md = [f"## Inglés → catalán: {len(segs)} subtítulos en {len(groups)} frases", "",
          "| Motor | Carga | Traducción (sin carga) |", "|---|---|---|"]
    md += [f"| {r['name']} | {r['load']:.1f} s | {r['secs']:.1f} s |" for r in results]
    md += ["", "Máquina: ejecutor de GitHub (CPU, sin GPU). En el portátil los tiempos serán otros.", "",
           "### Frases completas (lo que devuelve cada motor)", "",
           "| # | Original | " + " | ".join(names) + " |", "|---|---|" + "---|" * len(names)]
    for k, text in enumerate(texts):
        md.append(f"| {k + 1} | {cell(text)} | " + " | ".join(cell(r["groups"][k]) for r in results) + " |")
    md += ["", "### Por subtítulo (repartido con split_proportional)", "",
           "| # | Original | " + " | ".join(names) + " |", "|---|---|" + "---|" * len(names)]
    for i, s in enumerate(segs):
        md.append(f"| {i + 1} | {cell(s.text)} | " + " | ".join(cell(per_seg[n][i]) for n in names) + " |")
    text = "\n".join(md) + "\n"
    Path(a.out).write_text(text, encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    print(text)
    return 0 if all(all(g.strip() for g in r["groups"]) for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
