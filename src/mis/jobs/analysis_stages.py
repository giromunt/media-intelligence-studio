"""Etapas de análisis del pipeline (v0.4). Todas son opcionales.

- CAPTURES: detecta cambios de imagen (diapositivas, gráficos, pantallas) y
  extrae una captura de cada uno, sin repetidas (``work/captures``).
- ANALYSIS: describe las capturas con un modelo de visión local (si se pide) y
  redacta un análisis por tramos con verificación de citas y cifras
  (``work/analysis/report.json``). Una sola pasada alimenta resumen, informe y
  guía; cambiar solo los formatos o los minutos no vuelve a llamar al modelo.
- DOCUMENTS: maqueta en Word y/o PDF los documentos elegidos (transcripción,
  resumen, informe, guía) y, si se pide, copia las capturas a ``outputs``.

Todo se ejecuta en local (Ollama en este equipo); nada sale del ordenador.
"""

from __future__ import annotations
from mis.i18n import tr

import hashlib
import json
import shutil
from pathlib import Path

from mis.core import languages
from mis.core.config import atomic_write_text, read_text_with_retry
from mis.core.errors import MISError
from mis.jobs import documents as docs
from mis.jobs.model import OutputFile, SourceKind, Stage, StageState
from mis.jobs.store import output_stem
from mis.subtitles.model import Segment

DOC_VARIANTS = ("doc-transcript", "doc-summary", "doc-report", "doc-guide", "captures")

DOC_NAMES = {"summary": "resumen", "report": "informe", "guide": "guia"}


def _sha_file(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


# ---------------------------------------------------------------------------
# Análisis revisado por el usuario (pestaña «Informe»)
# ---------------------------------------------------------------------------


def report_file(job) -> Path:
    return job.work_dir / "analysis" / "report.json"


def edited_report_file(job) -> Path:
    return job.work_dir / "analysis" / "report.edited.json"


def load_report_data(job) -> dict | None:
    p = report_file(job)
    if not p.exists():
        return None
    return json.loads(read_text_with_retry(p))


def load_effective_report(job, apply_selection: bool = True):
    """Análisis que se maqueta: la versión retocada por el usuario si corresponde
    al análisis actual; sin las capturas que el usuario ha quitado."""
    from mis.analysis.summary import Report

    data = load_report_data(job)
    if data is None:
        return None
    report = Report.from_dict(data["report"])
    ed = edited_report_file(job)
    if ed.exists():
        try:
            edited = json.loads(read_text_with_retry(ed))
            if edited.get("base_key") == data.get("key"):
                report = Report.from_dict(edited["report"])
        except (ValueError, KeyError):
            pass
    if apply_selection:
        from mis.engines import scenes

        cdir = job.work_dir / "captures"
        if (cdir / "captures.json").exists() or (cdir / "selection.json").exists():
            excluded = set(scenes.CaptureSet.load(cdir).excluded)
            if excluded:
                report.captures = {k: v for k, v in report.captures.items() if k not in excluded}
                for sec in report.sections:
                    sec.captures = [c for c in sec.captures if c not in excluded]
                    for st in sec.steps:
                        if st.capture in excluded:
                            st.capture = None
    return report


def has_edited_report(job) -> bool:
    data = load_report_data(job)
    ed = edited_report_file(job)
    if data is None or not ed.exists():
        return False
    try:
        return json.loads(read_text_with_retry(ed)).get("base_key") == data.get("key")
    except ValueError:
        return False


def save_edited_report(job, report, base_key: str | None = None) -> None:
    """Guarda los textos revisados. ``base_key``: análisis sobre el que se editó;
    si entretanto se ha rehecho el análisis, no se mezclan (MISError)."""
    data = load_report_data(job)
    if data is None:
        raise MISError(tr("Este trabajo aún no tiene análisis."))
    if base_key is not None and base_key != data.get("key"):
        raise MISError(tr("El análisis se ha rehecho mientras editabas; vuelve a abrir el trabajo y repite los cambios."))
    atomic_write_text(edited_report_file(job), json.dumps(
        {"base_key": data.get("key"), "report": report.to_dict()}, ensure_ascii=False, indent=1))


def discard_edited_report(job) -> None:
    edited_report_file(job).unlink(missing_ok=True)


def _archive_edited(job, log) -> None:
    """El análisis se ha rehecho: los retoques anteriores se apartan (no se pierden)."""
    ed = edited_report_file(job)
    if ed.exists():
        import time as _t

        dest = ed.with_name(f"report.edited.{_t.strftime('%Y%m%d-%H%M%S')}.bak")
        ed.replace(dest)
        log(tr("El análisis se ha rehecho; tus retoques anteriores se guardan en {name}.", name = dest.name))


class AnalysisStagesMixin:
    # Atributos que aporta Pipeline: job, settings, cancel, engines, forced, fft,
    # log(), progress(), _set_stage(), _reusable(), _trim_tag()

    # ------------------------------------------------------------------
    @property
    def captures_dir(self) -> Path:
        return self.job.work_dir / "captures"

    @property
    def analysis_dir(self) -> Path:
        return self.job.work_dir / "analysis"

    def _segments(self) -> list[Segment]:
        doc = docs.load_transcript(self.job)
        return doc.segments if doc else []

    def _context(self, segments: list[Segment], t: float, before: float = 30, after: float = 15) -> str:
        return " ".join(s.text for s in segments if s.end >= t - before and s.start <= t + after)[:2500]

    def _llm(self, model: str):
        from mis.engines.llm import LocalLLM
        from mis.engines.translator import OllamaClient

        return LocalLLM(OllamaClient(self.settings.ollama_url, timeout=max(300, self.settings.analysis_timeout_s)), model)

    def _doc_speakers(self, segments):
        if not self.job.options.speakers:
            return None
        from mis.engines import speakers

        return speakers.labels_for_job(self.job.work_dir, segments)

    def _doc_time_offset(self) -> float:
        """Minuto del vídeo original en el que empieza el archivo procesado (recortes)."""
        return self.job.doc_time_offset()

    # ------------------------------------------------------------------
    # CAPTURES
    # ------------------------------------------------------------------
    def stage_captures(self) -> None:
        from mis.engines import scenes
        from mis.jobs.pipeline import file_identity, fingerprint

        job = self.job
        if not job.options.wants_captures:
            self._set_stage(Stage.CAPTURES, StageState.SKIPPED, tr("No solicitado"))
            return
        if job.source_kind == SourceKind.SUBTITLES.value or not job.has_video_stream():
            self._set_stage(Stage.CAPTURES, StageState.SKIPPED, tr("La fuente no tiene imagen"))
            return
        media = job.work_media()
        assert media is not None
        s = self.settings
        params = scenes.DetectParams(sensitivity=s.capture_sensitivity, interval=s.capture_interval,
                                     max_captures=s.max_captures)
        key = fingerprint("captures", file_identity(media), params.sensitivity, params.interval, params.max_captures)
        index = self.captures_dir / "captures.json"
        if self._reusable(Stage.CAPTURES, key, [index]):
            n = len(scenes.CaptureSet.load(self.captures_dir).captures)
            self._set_stage(Stage.CAPTURES, StageState.DONE, tr("Reutilizado ({n} capturas)", n = n))
            return
        self._set_stage(Stage.CAPTURES, StageState.RUNNING, tr("Buscando cambios de imagen"), key)
        self.log(tr("Buscando capturas (sensibilidad {sensitivity:.2f}, una muestra cada {interval:g} s).", sensitivity = params.sensitivity, interval = params.interval))
        previous = scenes.CaptureSet.load(self.captures_dir) if index.exists() else None
        if previous is not None:  # imágenes de una detección anterior (otro recorte o sensibilidad)
            for old in previous.captures:
                if not old.manual and old.file:
                    (self.captures_dir / old.file).unlink(missing_ok=True)
        caps = scenes.detect(self.fft, media, job.work_duration(), self.captures_dir, params, self.cancel, self.progress)
        cs = scenes.CaptureSet(caps, {"sensitivity": params.sensitivity, "interval": params.interval})
        if previous is not None:  # conservar la selección manual del usuario
            cs.captures += [c for c in previous.captures if c.manual]
            cs.excluded, cs.included = previous.excluded, previous.included
        cs.save_detected(self.captures_dir)
        cs.save_selection(self.captures_dir)
        repeated = sum(len(c.repeats) for c in caps)
        self.log(tr("{v} capturas distintas", v = len(caps)) + (tr("; {repeated} repeticiones descartadas.", repeated = repeated) if repeated else "."))
        self._set_stage(Stage.CAPTURES, StageState.DONE, tr("{v} capturas", v = len(caps)))

    def _capture_list(self, include_excluded: bool = False) -> list:
        from mis.engines import scenes

        if not any((self.captures_dir / n).exists() for n in ("captures.json", "selection.json")):
            return []
        cs = scenes.CaptureSet.load(self.captures_dir)
        self._capture_set = cs
        return [c for c in cs.captures if (include_excluded or c.id not in cs.excluded)
                and (self.captures_dir / c.file).exists()]

    # ------------------------------------------------------------------
    # ANALYSIS
    # ------------------------------------------------------------------
    def _describe_captures(self, llm, caps, segments: list[Segment], lang: str) -> dict[str, dict]:
        from mis.analysis.vision import analyze_capture
        from mis.jobs.pipeline import fingerprint

        out_dir = self.captures_dir / "analysis"
        out_dir.mkdir(parents=True, exist_ok=True)
        results: dict[str, dict] = {}
        for n, cap in enumerate(caps, 1):
            self.cancel.raise_if_cancelled()
            img = self.captures_dir / cap.file
            ctx = self._context(segments, cap.t)
            key = fingerprint("vision", _sha_file(img), llm.model, lang, hashlib.sha1(ctx.encode()).hexdigest())
            dest = out_dir / f"{cap.id}.json"
            if dest.exists() and Stage.ANALYSIS.value not in self.forced:
                try:
                    data = json.loads(read_text_with_retry(dest))
                    if data.get("key") == key:
                        results[cap.id] = data
                        continue
                except ValueError:
                    pass
            self.progress((n - 1) / len(caps), tr("Describiendo capturas · {n} de {v}", n = n, v = len(caps)))
            data = {"key": key, **analyze_capture(llm, img, lang, ctx)}
            atomic_write_text(dest, json.dumps(data, ensure_ascii=False, indent=1))
            results[cap.id] = data
            self.log(f"Captura {n}/{len(caps)} ({self._clock(cap.t)}): {data['title'] or data['kind']}"
                     + ("" if data["relevant"] else tr(" · descartada (no relevante)")))
        return results

    def _clock(self, t: float) -> str:
        from mis.subtitles.formats import format_clock

        return format_clock(t + self._doc_time_offset())

    def stage_analysis(self) -> None:
        from mis.analysis.summary import build_report
        from mis.jobs.pipeline import fingerprint

        job = self.job
        o = job.options
        if not o.wants_analysis:
            self._set_stage(Stage.ANALYSIS, StageState.SKIPPED, tr("No solicitado"))
            return
        segments = self._segments()
        labels = self._doc_speakers(segments)
        if labels:  # el modelo sabe quién dice qué (y puede atribuir citas)
            from mis.subtitles.formats import with_speaker_prefixes

            segments = with_speaker_prefixes(segments, labels)
        # Las capturas que el usuario quita no cambian el análisis (solo se dejan de
        # maquetar); las que añade sí, porque hay que escribir sobre ellas.
        caps = self._capture_list(include_excluded=True) if (o.doc_report or o.doc_guide) else []
        if not segments and not caps:
            raise MISError(tr("No hay transcripción ni capturas con las que redactar el resumen."),
                           hint=tr("Comprueba que el vídeo tiene voz."))
        lang = o.doc_language or "es"
        s = self.settings
        model = s.resolved_analysis_model()
        vmodel = s.resolved_vision_model()
        describe = bool(caps) and o.describe_captures
        mode = "guide" if o.doc_guide else ("multimodal" if caps else "summary")
        cap_key = [(c.id, c.t) for c in caps] + sorted(self._capture_set.included) if caps else []
        key = fingerprint("analysis", [(sg.start, sg.end, sg.text) for sg in segments], cap_key, mode, lang,
                          model, vmodel if describe else None, job.title)
        report_json = self.analysis_dir / "report.json"
        if self._reusable(Stage.ANALYSIS, key, [report_json]):
            self._set_stage(Stage.ANALYSIS, StageState.DONE, tr("Reutilizado (solo se vuelven a maquetar los documentos)"))
            return
        self._set_stage(Stage.ANALYSIS, StageState.RUNNING, tr("Analizando con {model}", model = model), key)
        llm = self._llm(model)
        llm.ensure_installed()
        cap_dicts: list[dict] = []
        if caps:
            descriptions: dict[str, dict] = {}
            if describe:
                vllm = llm if vmodel == model else self._llm(vmodel)
                if vllm is not llm:
                    vllm.ensure_installed()
                vllm.ensure_vision()
                self.log(tr("Describiendo {v} capturas con {vmodel} (en este equipo).", v = len(caps), vmodel = vmodel))
                descriptions = self._describe_captures(vllm, caps, segments, lang)
            for c in caps:
                a = descriptions.get(c.id)
                forced = c.manual or c.id in self._capture_set.included
                if not forced and a is not None and not a.get("relevant", True):
                    continue  # videollamada, persona hablando, pantalla vacía…
                analysis = {k: v for k, v in a.items() if k != "key"} if a else None
                cap_dicts.append({"id": c.id, "t": c.t, "start": c.start, "file": c.file, "analysis": analysis})
        self.log(tr("Redactando el análisis en {v} con {model}: {v2} segmentos", v = languages.name(lang), model = model, v2 = len(segments))
                 + (tr(" y {v} capturas.", v = len(cap_dicts)) if caps else "."))
        report = build_report(llm, segments, cap_dicts, mode, lang, job.original_language(),
                              job.source_info.get("title") or job.title, self.cancel, self.progress, self.log)
        report.source = {"job": job.id, "source": job.source, "duration": job.work_duration()}
        self.analysis_dir.mkdir(parents=True, exist_ok=True)
        _archive_edited(job, self.log)
        atomic_write_text(report_json, json.dumps({"key": key, "report": report.to_dict()}, ensure_ascii=False, indent=1))
        v = report.verification
        self.log(f"Verificación: {len(v.get('unverified_numbers', []))} cifras sin respaldo en el audio o las capturas; "
                 f"{v.get('quotes_converted_to_paraphrase', 0)} citas no literales convertidas en paráfrasis.")
        job.engines["analysis"] = {"engine": "ollama", "model": model, "vision_model": vmodel if describe else None,
                                   "mode": mode, "language": lang}
        job.save()
        self._set_stage(Stage.ANALYSIS, StageState.DONE,
                        tr("{v} apartados", v = len(report.sections)) + (tr(" · {v} capturas", v = len(cap_dicts)) if caps else ""))

    def _load_report(self):
        report = load_effective_report(self.job)
        if report is not None and has_edited_report(self.job):
            self.log(tr("Se usan los textos del informe revisados por ti."))
        return report

    # ------------------------------------------------------------------
    # DOCUMENTS
    # ------------------------------------------------------------------
    def stage_documents(self) -> None:
        from mis.analysis import render

        job = self.job
        o = job.options
        keep = [x for x in job.outputs if x.variant not in DOC_VARIANTS]
        if not o.wants_documents and not (o.captures and o.wants_captures):
            job.outputs = keep
            job.save()
            self._set_stage(Stage.DOCUMENTS, StageState.SKIPPED, tr("No solicitado"))
            return
        self._set_stage(Stage.DOCUMENTS, StageState.RUNNING, tr("Creando documentos"))
        stem = output_stem(job) + self._trim_tag()
        base = render.RenderOptions(
            include_timestamps=o.doc_timestamps,
            source_title=job.source_info.get("title") or job.title,
            duration=job.work_duration(),
            job_id=job.id,
            time_offset=self._doc_time_offset(),
        )
        made: list[OutputFile] = []
        fmts = [f for f in o.doc_formats if f in ("docx", "pdf")]
        names = {"docx": "Word", "pdf": "PDF"}

        def emit(writer, payload, dest: Path, variant: str, label: str, lang: str | None) -> None:
            self.cancel.raise_if_cancelled()
            self.progress(None, tr("Creando {name}", name = dest.name))
            try:
                writer(payload, dest)
            except OSError as exc:
                raise MISError(tr("No se ha podido guardar el documento."),
                               hint=tr("Cierra el archivo si lo tienes abierto en Word o en el visor de PDF y vuelve a intentarlo."),
                               detail=str(exc)) from exc
            made.append(OutputFile(dest.suffix[1:], job.rel(dest), lang, variant, label))

        # Transcripción (y traducciones)
        if o.doc_transcript:
            items = []
            orig = docs.load_transcript(job)
            if orig is not None:
                items.append((job.original_language() or "original", orig, "Original"))
            if o.doc_transcript_translations:
                for lang in job.effective_targets():
                    t = docs.load_translation(job, lang)
                    if t is not None:
                        items.append((lang, t, "Traducción"))
            for lang, d, kind in items:
                lname = languages.name(lang) if lang != "original" else "Original"
                note = ("Traducción automática local; revísala antes de usarla." if kind == "Traducción" else "")
                td = render.TranscriptDoc(job.source_info.get("title") or job.title,
                                          f"{lname} ({kind.lower()})", render.transcript_paragraphs(
                                              d.segments, speakers=self._doc_speakers(d.segments)), note)
                for fmt in fmts:
                    dest = job.outputs_dir / f"{stem}.transcripcion.{lang}.{fmt}"
                    writer = render.write_transcript_docx if fmt == "docx" else render.write_transcript_pdf
                    emit(lambda p, d_, w=writer: w(p, d_, base), td, dest, "doc-transcript",
                         tr("Transcripción · {lname} ({v})", lname = lname, v = names[fmt]), None if lang == "original" else lang)

        # Resumen, informe y guía (de un único análisis)
        if o.wants_analysis:
            report = self._load_report()
            if report is None:
                raise MISError(tr("Falta el análisis para crear el resumen o el informe."),
                               hint=tr("Usa «Rehacer › Volver a analizar»."))
            for kind, wanted in (("summary", o.doc_summary), ("report", o.doc_report), ("guide", o.doc_guide)):
                if not wanted:
                    continue
                if kind == "guide" and not any(sec.steps for sec in report.sections):
                    self.log(tr("Aviso: el vídeo no contiene pasos operativos; la guía estaría vacía y no se ha creado."))
                    continue
                opts = render.RenderOptions(**{**base.__dict__, "kind": kind})
                for fmt in fmts:
                    dest = job.outputs_dir / f"{stem}.{DOC_NAMES[kind]}.{fmt}"
                    writer = render.write_docx if fmt == "docx" else render.write_pdf
                    emit(lambda p, d_, w=writer, op=opts: w(p, self.captures_dir, d_, op), report, dest,
                         f"doc-{kind}", f"{render.DOC_LABELS[kind]} ({names[fmt]})", report.language)

        # Capturas sueltas
        if o.captures and o.wants_captures:
            caps = self._capture_list()
            folder = job.outputs_dir / "capturas"
            if folder.exists():
                for old in folder.glob("*.jpg"):  # solo imágenes creadas por la aplicación
                    old.unlink(missing_ok=True)
            if caps:
                folder.mkdir(parents=True, exist_ok=True)
                from mis.subtitles.formats import format_clock

                for n, c in enumerate(caps, 1):
                    t = format_clock(c.t + base.time_offset).replace(":", "-")
                    shutil.copy2(self.captures_dir / c.file, folder / f"{n:03d} - {t}.jpg")
                made.append(OutputFile("dir", job.rel(folder), None, "captures", f"Capturas ({len(caps)} imágenes)"))

        job.outputs = keep + made
        job.save()
        self.log(tr("Documentos creados: {v}.", v = len(made)))
        self._set_stage(Stage.DOCUMENTS, StageState.DONE, tr("{v} archivo{v2}", v = len(made), v2 = 's' if len(made) != 1 else ''))
