"""Etapas de inteligencia audiovisual del pipeline (v0.3).

- CAPTURES: detecta cambios de imagen y extrae capturas (``work/captures``).
- VISION: analiza cada captura seleccionada con un modelo de visión; caché por
  captura, de modo que deseleccionar o añadir capturas solo analiza lo nuevo.
- REPORT: resumen estructurado y verificado; Word y PDF en ``outputs``. Si solo
  cambian formatos o marcas de tiempo, se vuelve a maquetar sin llamar al modelo.

Si el trabajo trae un permiso de envío externo (``external_request``), se genera
además una versión del informe con ese proveedor para compararla.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from mis.core import languages
from mis.core.config import atomic_write_text, read_text_with_retry
from mis.core.errors import DependencyError, MISError
from mis.jobs import documents as docs
from mis.jobs.model import OutputFile, SourceKind, Stage, StageState
from mis.jobs.store import output_stem
from mis.subtitles.model import Segment


def _sha_file(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()[:16]


class AnalysisStagesMixin:
    # Estos atributos los aporta Pipeline.
    job = None
    settings = None
    cancel = None
    engines = None
    forced: set = set()

    # ------------------------------------------------------------------
    @property
    def captures_dir(self) -> Path:
        return self.job.work_dir / "captures"

    def _transcript_segments(self) -> list[Segment]:
        doc = docs.load_transcript(self.job)
        return doc.segments if doc else []

    def _context(self, segments: list[Segment], t: float, before: float = 30, after: float = 15) -> str:
        return " ".join(s.text for s in segments if s.end >= t - before and s.start <= t + after)[:2500]

    def _local_llm(self, model: str):
        from mis.engines.llm import LocalLLM
        from mis.engines.translator import OllamaClient

        return LocalLLM(OllamaClient(self.settings.ollama_url, timeout=max(300, self.settings.translation_timeout_s)),
                        model)

    def _external_llm(self):
        from mis.engines.llm import ExternalConsent, ExternalLLM, get_api_key

        req = self.job.external_request or {}
        if not req:
            return None
        consent = ExternalConsent.from_dict(req["consent"])
        key = get_api_key(req.get("account", "default"))
        if not key:
            raise DependencyError("Falta la clave de acceso del proveedor externo.",
                                  hint="Introdúcela en Ajustes › Proveedor externo.")
        return ExternalLLM(req["base_url"], req["model"], key, consent)

    # ------------------------------------------------------------------
    # CAPTURES
    # ------------------------------------------------------------------
    def stage_captures(self) -> None:
        from mis.engines import scenes

        job = self.job
        if not job.wants_captures():
            self._set_stage(Stage.CAPTURES, StageState.SKIPPED, "No solicitado")
            return
        if job.source_kind == SourceKind.SUBTITLES.value or not job.has_video_stream():
            self._set_stage(Stage.CAPTURES, StageState.SKIPPED, "La fuente no tiene imagen")
            return
        media = job.media_file()
        params = scenes.DetectParams(sensitivity=job.options.capture_sensitivity,
                                     interval=self.settings.capture_interval)
        key = self._fp("captures", self._media_id(media), params.sensitivity, params.interval, params.max_captures)
        out = self.captures_dir / "captures.json"
        if self._reusable(Stage.CAPTURES, key, [out]):
            n = len(scenes.CaptureSet.load(self.captures_dir).captures)
            self._set_stage(Stage.CAPTURES, StageState.DONE, f"Reutilizado ({n} capturas)")
            return
        self._set_stage(Stage.CAPTURES, StageState.RUNNING, "Buscando cambios de imagen", key)
        self.log(f"Detectando capturas (sensibilidad {params.sensitivity:.2f}, una muestra cada {params.interval:g} s).")
        old = scenes.CaptureSet.load(self.captures_dir)
        caps = scenes.detect(self.fft, media, float(job.source_info.get("duration") or 0), self.captures_dir,
                             params, self.cancel, self.progress)
        new = scenes.CaptureSet(caps + [c for c in old.captures if c.manual], {
            "sensitivity": params.sensitivity, "interval": params.interval})
        new.excluded, new.included = old.excluded, old.included
        new.save_detected(self.captures_dir)
        new.save_selection(self.captures_dir)
        repeated = sum(len(c.repeats) for c in caps)
        self.log(f"{len(caps)} capturas distintas" + (f"; {repeated} repeticiones descartadas." if repeated else "."))
        self._set_stage(Stage.CAPTURES, StageState.DONE, f"{len(caps)} capturas")

    # ------------------------------------------------------------------
    # VISION
    # ------------------------------------------------------------------
    def _analysis_dir(self, external: bool) -> Path:
        return self.captures_dir / ("analysis_external" if external else "analysis")

    def _analyse_captures(self, llm, external: bool, segments: list[Segment]) -> int:
        from mis.analysis.vision import analyze_capture
        from mis.engines import scenes

        cs = scenes.CaptureSet.load(self.captures_dir)
        todo = [c for c in cs.captures if c.id not in cs.excluded and (self.captures_dir / c.file).exists()]
        lang = self.job.report_language()
        adir = self._analysis_dir(external)
        adir.mkdir(parents=True, exist_ok=True)
        done = 0
        for n, cap in enumerate(todo, 1):
            self.cancel.raise_if_cancelled()
            img = self.captures_dir / cap.file
            ctx = self._context(segments, cap.t)
            key = self._fp("vision", _sha_file(img), llm.model, lang, hashlib.sha1(ctx.encode()).hexdigest())
            dest = adir / f"{cap.id}.json"
            if dest.exists() and Stage.VISION.value not in self.forced:
                try:
                    if json.loads(read_text_with_retry(dest)).get("key") == key:
                        continue
                except ValueError:
                    pass
            self.progress((n - 1) / len(todo), f"Analizando imagen {n} de {len(todo)} ({llm.name})")
            result = analyze_capture(llm, img, lang, ctx)
            atomic_write_text(dest, json.dumps({"key": key, **result}, ensure_ascii=False, indent=1))
            done += 1
            flag = "" if result["relevant"] else " · no relevante"
            self.log(f"Imagen {n}/{len(todo)} ({cap.id}): {result['title'] or result['kind']}{flag}")
        return done

    def stage_vision(self) -> None:
        job = self.job
        if not job.wants_captures() or not (self.captures_dir / "captures.json").exists():
            self._set_stage(Stage.VISION, StageState.SKIPPED, "Sin capturas que analizar")
            return
        model = self.settings.vision_model or "gemma3:4b"
        self._set_stage(Stage.VISION, StageState.RUNNING, f"Analizando imágenes con {model}")
        llm = self._local_llm(model)
        caps = llm.capabilities()
        if caps and "vision" not in caps:
            raise DependencyError(
                f"El modelo «{model}» de Ollama no admite imágenes.",
                hint="Elige un modelo con visión en Ajustes › Análisis (p. ej. gemma3:4b o qwen2.5vl).",
            )
        segments = self._transcript_segments()
        n = self._analyse_captures(llm, False, segments)
        ext = self._external_llm()
        if ext is not None:
            self.log(f"Análisis de imágenes con el proveedor externo autorizado ({ext.name}).")
            self._analyse_captures(ext, True, segments)
            job.external_request["consent"] = ext.consent.to_dict()
            job.save()
        self._set_stage(Stage.VISION, StageState.DONE, f"{n} imágenes analizadas" if n else "Reutilizado")

    # ------------------------------------------------------------------
    # REPORT
    # ------------------------------------------------------------------
    def _selected_captures(self, external: bool) -> list[dict]:
        from mis.engines import scenes

        if not self.job.wants_captures():
            return []
        cs = scenes.CaptureSet.load(self.captures_dir)
        out = []
        for c in cs.captures:
            p = self._analysis_dir(external) / f"{c.id}.json"
            analysis = json.loads(read_text_with_retry(p)) if p.exists() else None
            if analysis is None or not cs.is_selected(c, analysis.get("relevant")):
                continue
            analysis.pop("key", None)
            out.append({"id": c.id, "t": c.t, "start": c.start, "file": c.file, "analysis": analysis})
        return out

    def _report_paths(self, suffix: str) -> tuple[Path, dict[str, Path]]:
        stem = output_stem(self.job) + ".informe" + suffix
        return (self.job.work_dir / "report" / f"report{suffix or '.local'}.json",
                {fmt: self.job.outputs_dir / f"{stem}.{fmt}" for fmt in self.job.options.report_formats})

    def _make_report(self, llm, external: bool, segments: list[Segment]) -> list[OutputFile]:
        from mis.analysis import render
        from mis.analysis.summary import Report, build_report

        job = self.job
        mode = job.options.analysis_mode
        lang = job.report_language()
        caps = self._selected_captures(external)
        if not segments and not caps:
            raise MISError("No hay transcripción ni capturas con las que redactar el informe.",
                           hint="Comprueba que el vídeo tiene voz o elige un modo con capturas.")
        suffix = ("." + llm.host.split(".")[-2]) if external else ""
        report_json, outputs = self._report_paths(suffix)
        content_key = self._fp("report", [(s.start, s.end, s.text) for s in segments],
                               [(c["id"], c["analysis"]) for c in caps], mode, lang, llm.model, job.title)
        report = None
        if report_json.exists() and Stage.REPORT.value not in self.forced:
            try:
                data = json.loads(read_text_with_retry(report_json))
                if data.get("content_key") == content_key:
                    report = Report.from_dict(data["report"])
                    self.log(f"Informe reutilizado ({llm.name}); solo se vuelve a maquetar.")
            except (ValueError, KeyError):
                report = None
        if report is None:
            self.log(f"Redactando informe «{mode}» en {languages.name(lang)} con {llm.name}: "
                     f"{len(segments)} segmentos y {len(caps)} capturas.")
            report = build_report(llm, segments, caps, mode, lang, job.original_language(), job.title,
                                  self.cancel, self.progress, self.log)
            report.source = {"job": job.id, "source": job.source, "duration": job.source_info.get("duration")}
            atomic_write_text(report_json, json.dumps({"content_key": content_key, "report": report.to_dict()},
                                                      ensure_ascii=False, indent=1))
            v = report.verification
            self.log(f"Verificación: {len(v.get('unverified_numbers', []))} cifras sin respaldo, "
                     f"{v.get('quotes_converted_to_paraphrase', 0)} citas convertidas en paráfrasis.")
        opts = render.RenderOptions(job.options.include_timestamps, job.source_info.get("title") or job.title,
                                    float(job.source_info.get("duration") or 0), job.id, external)
        files = []
        label_engine = f" · {llm.host}" if external else ""
        for fmt, dest in outputs.items():
            self.progress(None, f"Generando {fmt.upper()}")
            if fmt == "docx":
                render.write_docx(report, self.captures_dir, dest, opts)
            elif fmt == "pdf":
                render.write_pdf(report, self.captures_dir, dest, opts)
            else:
                continue
            files.append(OutputFile(fmt, job.rel(dest), lang, "report-external" if external else "report",
                                    f"Informe {fmt.upper()}{label_engine}"))
        return files

    def stage_report(self) -> None:
        job = self.job
        if job.options.analysis_mode == "none":
            self._set_stage(Stage.REPORT, StageState.SKIPPED, "No solicitado")
            return
        model = self.settings.summary_model or self.settings.ollama_model
        self._set_stage(Stage.REPORT, StageState.RUNNING, f"Redactando con {model}")
        segments = self._transcript_segments()
        files = self._make_report(self._local_llm(model), False, segments)
        try:
            ext = self._external_llm()
            if ext is not None:
                self.log(f"Generando el informe comparativo con {ext.name} (envío autorizado).")
                files += self._make_report(ext, True, segments)
        finally:
            if job.external_request:
                # Permiso de un solo uso: se consume aunque el envío falle.
                job.engines["external_last"] = {k: job.external_request.get(k) for k in ("base_url", "model")}
                job.external_request = {}
                job.save()
        keep = [o for o in job.outputs if o.variant not in ("report", "report-external")
                or (o.variant == "report-external" and not any(f.variant == "report-external" for f in files))]
        job.outputs = keep + files
        job.engines["report"] = {"engine": "ollama", "model": model, "vision_model": self.settings.vision_model}
        job.save()
        self._set_stage(Stage.REPORT, StageState.DONE, ", ".join(Path(f.path).suffix[1:].upper() for f in files))

    # ------------------------------------------------------------------
    def _fp(self, *parts) -> str:
        from mis.jobs.pipeline import fingerprint

        return fingerprint(*parts)

    def _media_id(self, media: Path) -> list:
        from mis.jobs.pipeline import file_identity

        return file_identity(media)
