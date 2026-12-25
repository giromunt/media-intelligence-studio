"""Orquestación de un trabajo: etapas independientes, reejecutables y con caché.

Cada etapa calcula una *huella* (``key``) a partir de sus parámetros y de sus
entradas. Si la etapa ya se completó con la misma huella y sus resultados
siguen en disco, se reutiliza sin volver a ejecutarse. Así, por ejemplo,
cambiar el estilo de los subtítulos solo repite la etapa de vídeo, y añadir un
idioma destino solo traduce ese idioma.

Este módulo no depende de Qt: la interfaz recibe los eventos mediante un
``Reporter`` y la cola los convierte en señales.
"""

from __future__ import annotations
from mis.i18n import tr

import hashlib
import json
import logging
import shutil
import time
import traceback
from pathlib import Path
from typing import Callable, Protocol

from mis.core import languages
from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.core.errors import CancelledError, MISError
from mis.engines import ffmpeg as ff
from mis.jobs import documents as docs
from mis.jobs.model import (
    STAGE_LABELS,
    STAGE_ORDER,
    Job,
    JobStatus,
    OutputFile,
    SourceKind,
    Stage,
    StageState,
    now_iso,
)
from mis.jobs.analysis_stages import AnalysisStagesMixin
from mis.jobs.store import output_stem
from mis.subtitles import formats as subfmt
from mis.subtitles.model import Segment, SubtitleDocument

log = logging.getLogger(__name__)


class Reporter(Protocol):
    def stage(self, job: Job, stage: Stage, state: StageState, message: str = "") -> None: ...
    def progress(self, job: Job, fraction: float | None, text: str) -> None: ...
    def log(self, job: Job, message: str) -> None: ...
    def segment(self, job: Job, segment: Segment) -> None: ...


class NullReporter:
    def stage(self, job, stage, state, message=""):
        pass

    def progress(self, job, fraction, text):
        pass

    def log(self, job, message):
        pass

    def segment(self, job, segment):
        pass


def fingerprint(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()[:16]


def file_identity(p: Path) -> list:
    st = p.stat()
    return [str(p.resolve()), st.st_size, st.st_mtime_ns]


def file_sha(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


class EngineFactory:
    """Crea los motores. Se sustituye en las pruebas por dobles controlados."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def ffmpeg(self) -> ff.FFmpegTools:
        return ff.FFmpegTools.from_settings(self.settings)

    def downloader(self):
        from mis.engines.downloader import Downloader

        return Downloader(self.settings)

    def transcriber(self):
        from mis.engines.transcriber import Transcriber

        return Transcriber(self.settings)

    def translator(self):
        from mis.engines.translator import Translator

        return Translator(self.settings)


def vocabulary_prompt(vocabulary: str, glossary: str = "") -> str:
    """Nombres y términos del trabajo (y los términos de origen del glosario) para Whisper."""
    from mis.engines.translator import parse_glossary

    terms: list[str] = []
    for chunk in (vocabulary or "").replace(";", "\n").replace(",", "\n").splitlines():
        t = chunk.strip()
        if t and t not in terms:
            terms.append(t)
    for a, _b in parse_glossary(glossary):
        if a not in terms:
            terms.append(a)
    return ", ".join(terms)[:200]


def merge_glossaries(general: list[tuple[str, str]], job: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """El glosario del trabajo manda sobre el general para el mismo término."""
    own = {a.lower() for a, _b in job}
    return [p for p in general if p[0].lower() not in own] + job


class BookStagesMixin:
    """Traducción de libros EPUB (v0.7). Usa los atributos de Pipeline."""

    @property
    def book_dir(self) -> Path:
        return self.job.work_dir / "book"

    def book_acquire(self) -> None:
        from mis.engines import epub

        job = self.job
        src = Path(job.source)
        if not src.is_file():
            raise MISError(tr("El libro ya no existe en su ubicación."),
                           hint=tr("Ruta esperada: {src}. Vuelve a importarlo o restáuralo en esa carpeta.", src = src))
        key = fingerprint("book", file_identity(src))
        if self._reusable(Stage.ACQUIRE, key, [src]) and job.source_info.get("units"):
            self._set_stage(Stage.ACQUIRE, StageState.DONE, tr("Reutilizado"))
            return
        self._set_stage(Stage.ACQUIRE, StageState.RUNNING, tr("Leyendo el libro"), key)
        book = epub.Book(src)
        try:
            words = sum(len(u.plain.split()) for u in book.units)
            job.source_info = {"origin": "book", "original_path": str(src.resolve()), "imported_at": now_iso(),
                               "title": book.title, "author": book.author, "language": book.language,
                               "units": len(book.units), "words": words}
            if book.title:
                job.title = book.title + (f" — {book.author}" if book.author else "")
            cover = book.cover_bytes()
            if cover and cover[1] in (".jpg", ".jpeg", ".png"):
                try:
                    (job.work_dir / "thumb.jpg").write_bytes(cover[0])  # Qt reconoce el formato por el contenido
                except OSError:
                    pass
        finally:
            book.close()
        if not job.source_info["units"]:
            raise MISError(tr("No se ha encontrado texto en el libro."),
                           hint=tr("Puede ser un libro de imágenes (cómic, escaneado); esos no se pueden traducir."))
        self.log(f"Libro: «{job.source_info['title']}» · {job.source_info['units']} párrafos y títulos · "
                 f"unas {words:,} palabras · idioma declarado: {languages.name(job.source_info['language'])}."
                 .replace(",", "."))
        job.save()
        self._set_stage(Stage.ACQUIRE, StageState.DONE, f"{words:,} palabras".replace(",", "."))

    def book_translate(self) -> None:
        from mis.engines import booktrans, nmt
        from mis.engines.translator import parse_glossary

        job = self.job
        s = self.settings
        targets = list(job.options.target_languages)
        if not targets:
            raise MISError(tr("No se ha elegido ningún idioma al que traducir el libro."),
                           hint=tr("Abre «Opciones…» y elige el idioma de destino."))
        src = job.options.source_language or job.source_info.get("language")
        glossary = merge_glossaries(parse_glossary(s.glossary), parse_glossary(job.options.glossary))
        source = Path(job.source)
        stem = output_stem(job)
        key = fingerprint("book-translate", file_identity(source), src, targets, glossary,
                          [list(map(str, nmt.choose(s, src, t, books=True))) for t in targets], s.ollama_model)
        outs = [job.outputs_dir / f"{stem}.{t}.epub" for t in targets]
        if self._reusable(Stage.TRANSLATE, key, outs):
            self._set_stage(Stage.TRANSLATE, StageState.DONE, tr("Reutilizado"))
            return
        self._set_stage(Stage.TRANSLATE, StageState.RUNNING, tr("Traduciendo el libro"), key)
        if Stage.TRANSLATE.value in self.forced and self.book_dir.is_dir():
            for f in self.book_dir.glob("progress.*.jsonl"):  # «Volver a traducir»: desde cero
                f.unlink(missing_ok=True)
        made = []
        used = {}
        for n, (lang, dest) in enumerate(zip(targets, outs), 1):
            self.cancel.raise_if_cancelled()

            def prog(frac, text, n=n, lang=lang):
                overall = ((n - 1) + (frac or 0)) / len(targets)
                self.progress(overall, text + (tr(" · {v}", v = languages.name(lang)) if len(targets) > 1 else ""))

            stats = booktrans.translate_book(s, source, dest, lang, self.book_dir, src, glossary,
                                             self.cancel, prog, self.log)
            used[lang] = stats["engine"]
            extra = []
            if stats["markup_projected"]:
                extra.append(f"{stats['markup_projected']} párrafos con cursivas o enlaces recolocados por posición")
            if stats["failed"]:
                extra.append(f"{stats['failed']} párrafos sin traducir (se dejan en el original)")
            self.log(tr("Libro traducido a {v}: {name}", v = languages.name(lang), name = dest.name) + (" · " + "; ".join(extra) if extra else "."))
            made.append(OutputFile("epub", job.rel(dest), lang, "book", f"Libro · {languages.name(lang)} (EPUB)"))
        job.outputs = [o for o in job.outputs if o.variant != "book"] + made
        job.engines["translation"] = {"engine": "book", "by_language": used}
        job.save()
        self._set_stage(Stage.TRANSLATE, StageState.DONE, ", ".join(languages.name(t) for t in targets))


class Pipeline(AnalysisStagesMixin, BookStagesMixin):
    def __init__(
        self,
        job: Job,
        settings: Settings,
        reporter: Reporter | None = None,
        cancel: CancelToken | None = None,
        engines: EngineFactory | None = None,
    ) -> None:
        self.job = job
        self.settings = settings
        self.reporter = reporter or NullReporter()
        self.cancel = cancel or CancelToken()
        self.engines = engines or EngineFactory(settings)
        self._ff: ff.FFmpegTools | None = None
        self.forced: set[str] = set(job.force_stages)

    # ------------------------------------------------------------------
    # Utilidades
    # ------------------------------------------------------------------
    def log(self, message: str) -> None:
        line = f"[{now_iso()}] {message}"
        try:
            with open(self.job.path("job.log"), "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        log.info("[%s] %s", self.job.id, message)
        self.reporter.log(self.job, message)

    def progress(self, fraction: float | None, text: str) -> None:
        self.reporter.progress(self.job, fraction, text)

    @property
    def fft(self) -> ff.FFmpegTools:
        if self._ff is None:
            self._ff = self.engines.ffmpeg()
            self.job.engines["ffmpeg"] = self._ff.version()
        return self._ff

    def _set_stage(self, stage: Stage, state: StageState, message: str = "", key: str | None = None) -> None:
        rec = self.job.stage(stage)
        rec.state = state.value
        rec.message = message
        if key is not None:
            rec.key = key
        if state == StageState.RUNNING:
            rec.started_at = now_iso()
            rec.finished_at = ""
            self.job.current_stage = stage.value
        elif state in (StageState.DONE, StageState.ERROR, StageState.CANCELLED, StageState.SKIPPED):
            rec.finished_at = now_iso()
        self.job.save()
        self.reporter.stage(self.job, stage, state, message)

    def _reusable(self, stage: Stage, key: str, outputs: list[Path]) -> bool:
        if stage.value in self.forced:
            return False
        rec = self.job.stage(stage)
        return rec.state == StageState.DONE.value and rec.key == key and all(p.exists() for p in outputs)

    # ------------------------------------------------------------------
    # Ejecución
    # ------------------------------------------------------------------
    def run(self) -> bool:
        job = self.job
        job.status = JobStatus.RUNNING.value
        job.error = {}
        job.save()
        self.log(tr("Inicio del trabajo «{title}»", title = job.title))
        if self.forced:
            from mis.jobs.model import STAGE_LABELS as _L

            self.log(tr("Se rehacen a petición del usuario: ") + ", ".join(_L[Stage(x)] for x in sorted(self.forced)))
        current: Stage | None = None
        try:
            if job.is_book:  # libros: flujo propio (fuente → traducción)
                steps = [(Stage.ACQUIRE, self.book_acquire), (Stage.TRANSLATE, self.book_translate)]
            else:
                steps = [(st, getattr(self, f"stage_{st.value}")) for st in STAGE_ORDER]
            for stage, fn in steps:
                self.cancel.raise_if_cancelled()
                current = stage
                fn()
            job.status = JobStatus.COMPLETED.value
            job.current_stage = ""
            job.force_stages = []
            self._save_final()
            self.progress(1.0, tr("Completado"))
            self.log(tr("Trabajo completado."))
            return True
        except CancelledError:
            if current:
                rec = job.stage(current)
                rec.state = StageState.CANCELLED.value
                rec.message = "Cancelado"
                rec.finished_at = now_iso()
                self.reporter.stage(job, current, StageState.CANCELLED, "Cancelado")
            job.status = JobStatus.CANCELLED.value
            self._save_final()
            self.log(tr("Trabajo cancelado por el usuario."))
            return False
        except MISError as exc:
            self._fail(current, exc)
            return False
        except Exception as exc:  # error no previsto: mensaje claro + traza en el registro
            err = MISError(
                tr("Se ha producido un error inesperado."),
                hint=tr("Consulta el registro del trabajo. Puedes reintentar: las etapas completadas se reutilizarán."),
                detail="".join(traceback.format_exception(exc)),
            )
            self._fail(current, err)
            return False

    def _fail(self, stage: Stage | None, exc: MISError) -> None:
        """Registra el error. Nunca debe lanzar: si no, el trabajo quedaría «en curso»."""
        job = self.job
        if stage:
            rec = job.stage(stage)
            rec.state = StageState.ERROR.value
            rec.message = exc.message
            rec.finished_at = now_iso()
        job.status = JobStatus.ERROR.value
        job.error = {**exc.to_dict(), "stage": stage.value if stage else ""}
        self._save_final()
        if stage:
            try:
                self.reporter.stage(job, stage, StageState.ERROR, exc.message)
            except Exception:
                log.exception("Error notificando el fallo")
        self.log(tr("ERROR: {message}", message = exc.message) + (f" — {exc.hint}" if exc.hint else ""))
        if exc.detail:
            self.log(tr("Detalle técnico:\n") + exc.detail.strip()[-6000:])

    def _save_final(self) -> None:
        """Guardado del estado final con reintentos adicionales."""
        for attempt in range(3):
            try:
                self.job.save()
                return
            except OSError:
                log.exception("No se pudo guardar el manifiesto (intento %d)", attempt + 1)
                time.sleep(0.5)

    # ------------------------------------------------------------------
    # 1. Obtención de la fuente
    # ------------------------------------------------------------------
    def stage_acquire(self) -> None:
        job = self.job
        kind = SourceKind(job.source_kind)
        if kind == SourceKind.SUBTITLES:
            self._set_stage(Stage.ACQUIRE, StageState.SKIPPED, tr("Solo subtítulos: no hay medio que obtener"))
            return
        if kind == SourceKind.URL:
            o = job.options
            section = None
            if o.trimmed and o.section_download:
                section = (float(o.trim_start or 0.0), None if o.trim_end is None else float(o.trim_end))
            key = fingerprint("url", job.source, o.download_quality, section, o.trim_exact if section else None)
            media = job.media_file()
            if media and self._reusable(Stage.ACQUIRE, key, [media]):
                self._ensure_thumbnail()
                self._set_stage(Stage.ACQUIRE, StageState.DONE, tr("Reutilizado (ya descargado)"))
                return
            self._set_stage(Stage.ACQUIRE, StageState.RUNNING, tr("Descargando"), key)
            dl = self.engines.downloader()
            old = job.media_file()
            if section:
                self.log(f"Descargando solo el tramo {subfmt.format_clock(section[0])}–"
                         f"{'final' if section[1] is None else subfmt.format_clock(section[1])} de {job.source}")
                result = dl.download(job.source, job.source_dir, o.download_quality, self.cancel, self.progress,
                                     section=section, exact_cuts=o.trim_exact)
            else:
                self.log(tr("Descargando {source} (calidad: {download_quality})", source = job.source, download_quality = o.download_quality))
                result = dl.download(job.source, job.source_dir, o.download_quality, self.cancel, self.progress)
            if old and old.exists() and old.resolve() != result.path.resolve() and old.parent == job.source_dir:
                old.unlink(missing_ok=True)  # descarga anterior sustituida (creada por la aplicación)
            job.media_path = job.rel(result.path)
            meta = result.metadata
            if meta.get("title"):
                job.title = meta["title"]
            job.source_info = {"origin": "url", "url": job.source, "downloaded_at": now_iso(), **meta}
            if section:
                job.source_info["section"] = [section[0], section[1]]
            job.engines["yt-dlp"] = getattr(dl, "version", "")
            self.log(tr("Descargado: {name}", name = result.path.name))
        else:
            src = Path(job.source)
            if not src.is_file():
                raise MISError(
                    tr("El archivo original ya no existe en su ubicación."),
                    hint=tr("Ruta esperada: {src}. Vuelve a importarlo o restáuralo en esa carpeta.", src = src),
                )
            key = fingerprint("file", file_identity(src), self.settings.copy_local_sources)
            media = job.media_file()
            if media and self._reusable(Stage.ACQUIRE, key, [media]):
                self._ensure_thumbnail()
                self._set_stage(Stage.ACQUIRE, StageState.DONE, tr("Reutilizado"))
                return
            self._set_stage(Stage.ACQUIRE, StageState.RUNNING, tr("Importando"), key)
            if self.settings.copy_local_sources:
                dest = job.source_dir / src.name
                self.progress(None, tr("Copiando el archivo al trabajo"))
                shutil.copy2(src, dest)
                job.media_path = job.rel(dest)
            else:
                job.media_path = str(src.resolve())
            job.source_info = {"origin": "file", "original_path": str(src.resolve()), "imported_at": now_iso()}
        media = job.media_file()
        assert media is not None
        self.progress(None, tr("Analizando el archivo"))
        info = ff.probe(self.fft, media)
        job.source_info.update(info)
        sec = job.source_info.get("section")
        if sec and sec[1] is None:
            sec[1] = sec[0] + float(info.get("duration") or 0)
        if not info.get("has_audio") and not job.options.subtitle_path and not job.options.media_only:
            raise MISError(tr("El archivo no contiene audio."), hint=tr("Elige un vídeo o audio con sonido, o aporta un VTT/SRT."))
        dur = subfmt.format_clock(info.get("duration", 0))
        desc = f"{dur} · " + (f"{info.get('width')}×{info.get('height')} {info.get('video_codec')}" if info.get("has_video") else "solo audio")
        self.log(tr("Fuente: {name} ({desc})", name = media.name, desc = desc))
        self._ensure_thumbnail()
        self._set_stage(Stage.ACQUIRE, StageState.DONE, desc)

    def _ensure_thumbnail(self) -> None:
        job = self.job
        thumb = job.work_dir / "thumb.jpg"
        media = job.media_file()
        if thumb.exists() or not media or not job.has_video_stream() or not media.exists():
            return
        try:
            ff.extract_thumbnail(self.fft, media, thumb, float(job.source_info.get("duration") or 0))
        except Exception:  # la miniatura es decorativa: nunca detiene el trabajo
            log.debug("Sin miniatura para %s", job.id, exc_info=True)

    # ------------------------------------------------------------------
    # 1b. Recorte
    # ------------------------------------------------------------------
    def stage_clip(self) -> None:
        job = self.job
        o = job.options
        if job.source_kind == SourceKind.SUBTITLES.value or not o.trimmed:
            if job.source_info.pop("clip", None) is not None:
                job.save()
            self._set_stage(Stage.CLIP, StageState.SKIPPED, tr("Sin recorte"))
            return
        media = job.media_file()
        assert media is not None
        total = float(job.source_info.get("duration") or 0)
        off = job.media_offset()
        start = max(0.0, float(o.trim_start or 0.0) - off)
        end = (float(o.trim_end) - off) if o.trim_end is not None else total
        if total > 0:
            end = min(end, total)
            if start >= total - 0.05:
                raise MISError(
                    tr("El inicio del recorte queda después del final del vídeo."),
                    hint=tr("El vídeo dura {v}. Revisa el recorte en Opciones.", v = subfmt.format_clock(total + off)),
                )
        if end - start < 0.5:
            raise MISError(tr("El recorte es demasiado corto (menos de medio segundo)."),
                           hint=tr("Revisa los tiempos de inicio y fin en Opciones."))
        label = f"{subfmt.format_clock(start + off)} – {subfmt.format_clock(end + off)}"
        if job.section() and start < 0.05 and (total <= 0 or end >= total - 0.3):
            job.source_info["clip"] = {"start": off, "end": off + (end - start), "duration": end - start, "path": ""}
            self._set_stage(Stage.CLIP, StageState.DONE, tr("{label} · tramo descargado directamente", label = label))
            return
        key = fingerprint("clip", file_identity(media), round(start, 3), round(end, 3), o.trim_exact)
        prev = job.clip_info()
        prev_path = job.path(prev["path"]) if prev.get("path") else None
        if prev_path and self._reusable(Stage.CLIP, key, [prev_path]):
            self._set_stage(Stage.CLIP, StageState.DONE, tr("{label} · reutilizado", label = label))
            return
        mode = "exacto (recodifica)" if o.trim_exact else "rápido (sin recodificar)"
        self._set_stage(Stage.CLIP, StageState.RUNNING, tr("Recortando {label}", label = label), key)
        self.log(tr("Recortando {label} — corte {mode}.", label = label, mode = mode))
        info = job.source_info
        clip = ff.cut_media(self.fft, media, job.work_dir, start, end, o.trim_exact, bool(info.get("has_video")),
                            info.get("video_codec"), info.get("audio_codec"), self.cancel, self.progress)
        cinfo = ff.probe(self.fft, clip)
        job.source_info["clip"] = {
            "path": job.rel(clip), "start": off + start, "end": off + end,
            "duration": float(cinfo.get("duration") or (end - start)),
            "video_codec": cinfo.get("video_codec"), "audio_codec": cinfo.get("audio_codec"),
        }
        job.save()
        self._set_stage(Stage.CLIP, StageState.DONE,
                        f"{label} ({subfmt.format_clock(job.work_duration())}) · {mode.split(' ')[0]}")

    def _work_info(self) -> dict:
        """Códecs y duración del medio de trabajo (recorte o fuente)."""
        info = self.job.source_info
        clip = self.job.clip_info()
        out = {"has_video": bool(info.get("has_video")), "has_audio": bool(info.get("has_audio")),
               "video_codec": info.get("video_codec"), "audio_codec": info.get("audio_codec"),
               "duration": self.job.work_duration()}
        if clip.get("path"):
            out.update(video_codec=clip.get("video_codec"), audio_codec=clip.get("audio_codec"))
        return out

    # ------------------------------------------------------------------
    # 2. Audio
    # ------------------------------------------------------------------
    def _uses_whisper(self) -> bool:
        return (self.job.source_kind != SourceKind.SUBTITLES.value and not self.job.options.subtitle_path
                and not self.job.options.media_only)

    def stage_audio(self) -> None:
        job = self.job
        if job.options.media_only:
            self._set_stage(Stage.AUDIO, StageState.SKIPPED, tr("Solo vídeo/audio: no se transcribe"))
            return
        if not self._uses_whisper():
            self._set_stage(Stage.AUDIO, StageState.SKIPPED, tr("Se usan subtítulos existentes"))
            return
        media = job.work_media()
        assert media is not None
        wav = job.work_dir / "audio.wav"
        key = fingerprint("audio", file_identity(media))
        if self._reusable(Stage.AUDIO, key, [wav]):
            self._set_stage(Stage.AUDIO, StageState.DONE, tr("Reutilizado"))
            return
        self._set_stage(Stage.AUDIO, StageState.RUNNING, tr("Extrayendo audio"), key)
        ff.extract_audio(self.fft, media, wav, job.work_duration(), self.cancel, self.progress)
        self._set_stage(Stage.AUDIO, StageState.DONE, tr("WAV 16 kHz ({v:.0f} MB)", v = wav.stat().st_size / 1e6))

    # ------------------------------------------------------------------
    # 3. Transcripción (o importación de VTT/SRT)
    # ------------------------------------------------------------------
    def stage_transcribe(self) -> None:
        job = self.job
        out = docs.transcript_path(job)
        if job.options.media_only:
            self._set_stage(Stage.TRANSCRIBE, StageState.SKIPPED, tr("No solicitado"))
            return
        if not self._uses_whisper():
            sub = Path(job.source if job.source_kind == SourceKind.SUBTITLES.value else job.options.subtitle_path)
            if not sub.is_file():
                raise MISError(tr("No se encuentra el archivo de subtítulos."), hint=str(sub))
            key = fingerprint("import", file_sha(sub), job.options.source_language)
            if self._reusable(Stage.TRANSCRIBE, key, [out]):
                self._set_stage(Stage.TRANSCRIBE, StageState.DONE, tr("Reutilizado (subtítulos importados)"))
                self._restore_language()
                return
            self._set_stage(Stage.TRANSCRIBE, StageState.RUNNING, tr("Importando subtítulos"), key)
            try:
                doc = subfmt.load_subtitles(sub)
            except (ValueError, OSError) as exc:
                raise MISError(tr("No se ha podido leer el archivo de subtítulos."), hint=tr("Debe ser un SRT o VTT válido."), detail=str(exc)) from exc
            if not doc.segments:
                raise MISError(tr("El archivo de subtítulos no contiene ningún segmento legible."))
            doc.language = job.options.source_language or doc.language
            doc.meta.update({"engine": "import", "file": str(sub)})
            doc.save_json(out)
            self._archive_stale_transcript_edits()
            job.detected_language = doc.language
            if job.source_kind == SourceKind.SUBTITLES.value and not job.source_info:
                job.source_info = {"origin": "subtitles", "original_path": str(sub)}
            for seg in doc.segments:
                self.reporter.segment(job, seg)
            self.log(tr("Importados {v} segmentos de {name} (sin volver a transcribir).", v = len(doc.segments), name = sub.name))
            self._set_stage(Stage.TRANSCRIBE, StageState.DONE, tr("{v} segmentos importados", v = len(doc.segments)))
            return

        wav = job.work_dir / "audio.wav"
        s = self.settings
        vocab = vocabulary_prompt(job.options.vocabulary)  # (el glosario solo afecta a la traducción)
        key = fingerprint(
            "whisper", file_identity(wav), job.options.whisper_model, job.options.source_language, s.whisper_backend,
            *([vocab] if vocab else []),  # sin vocabulario, la huella es la de versiones anteriores
        )
        if self._reusable(Stage.TRANSCRIBE, key, [out]):
            self._set_stage(Stage.TRANSCRIBE, StageState.DONE, tr("Reutilizado (ya transcrito)"))
            self._restore_language()
            return
        lang_txt = languages.name(job.options.source_language) if job.options.source_language else tr("detección automática")
        self._set_stage(Stage.TRANSCRIBE, StageState.RUNNING, tr("Whisper {whisper_model} · {lang_txt}", whisper_model = job.options.whisper_model, lang_txt = lang_txt), key)
        from mis.engines.transcriber import TranscriptionRequest

        transcriber = self.engines.transcriber()
        partial = job.work_dir / "transcript.partial.jsonl"
        if Stage.TRANSCRIBE.value in self.forced:
            partial.unlink(missing_ok=True)
        req = TranscriptionRequest(
            audio=wav,
            output=job.work_dir / "transcript.whisper.json",
            model=job.options.whisper_model,
            language=job.options.source_language,
            duration=job.work_duration(),
            partial=partial,
            vocabulary=vocab,
        )
        self.log(tr("Transcribiendo con Whisper ({whisper_model}, {lang_txt}).", whisper_model = job.options.whisper_model, lang_txt = lang_txt))
        doc = transcriber.transcribe(
            req,
            cancel=self.cancel,
            progress=self.progress,
            on_segment=lambda seg: self.reporter.segment(job, seg),
            on_log=self.log,
        )
        if not doc.segments:
            raise MISError(
                tr("Whisper no ha reconocido ningún texto en el audio."),
                hint=tr("Comprueba que el audio contiene voz y que el idioma de origen es correcto."),
            )
        doc.save_json(out)
        self._archive_stale_transcript_edits()
        req.output.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
        job.detected_language = doc.language
        job.engines["whisper"] = doc.meta
        if doc.meta.get("elapsed_s"):
            from mis.core import eta

            eta.record_transcription(str(doc.meta.get("engine")), job.options.whisper_model,
                                     job.work_duration(), float(doc.meta["elapsed_s"]))
        self.log(tr("Transcripción terminada: {v} segmentos · idioma {v2}.", v = len(doc.segments), v2 = languages.name(doc.language)))
        self._set_stage(Stage.TRANSCRIBE, StageState.DONE, tr("{v} segmentos · {v2}", v = len(doc.segments), v2 = languages.name(doc.language)))

    def _archive_stale_transcript_edits(self) -> None:
        """Una transcripción nueva deja obsoletas las correcciones anteriores: se apartan, no se borran."""
        bak = docs.discard_transcript_edits(self.job)
        if bak:
            self.log(tr("Aviso: hay una transcripción nueva; las correcciones anteriores se han guardado en {name}.", name = bak.name))

    def _restore_language(self) -> None:
        if not self.job.detected_language:
            doc = docs.load_transcript(self.job, edited=False)
            if doc:
                self.job.detected_language = doc.language

    # ------------------------------------------------------------------
    # 4. Traducción
    # ------------------------------------------------------------------
    def stage_speakers(self) -> None:
        from mis.engines import speakers

        job = self.job
        o = job.options
        if o.media_only or not o.speakers:
            self._set_stage(Stage.SPEAKERS, StageState.SKIPPED, tr("No solicitado"))
            return
        wav = job.work_dir / "audio.wav"
        if not wav.exists():
            self._set_stage(Stage.SPEAKERS, StageState.SKIPPED, tr("Sin audio (subtítulos importados)"))
            return
        key = fingerprint("speakers", file_identity(wav), o.num_speakers,
                          self.settings.speaker_threshold if o.num_speakers <= 0 else None, speakers.MODEL_VERSION)
        prev = speakers.SpeakerData.load(job.work_dir)
        if prev is not None and prev.key == key and Stage.SPEAKERS.value not in self.forced:
            self._set_stage(Stage.SPEAKERS, StageState.DONE, tr("Reutilizado ({v} voces)", v = len(prev.speaker_ids())), key)
            return
        how = f"{o.num_speakers} personas" if o.num_speakers > 0 else "número automático"
        self._set_stage(Stage.SPEAKERS, StageState.RUNNING, tr("Identificando hablantes ({how})", how = how), key)
        self.log(tr("Identificando hablantes en este equipo ({how}).", how = how))
        turns = speakers.diarize(self.settings, wav, job.work_dir / "speakers.raw.json", o.num_speakers,
                                 self.cancel, self.progress, self.log)
        data = speakers.SpeakerData(key, turns)
        if prev is not None:
            # Conservar los nombres puestos por el usuario; los cambios por segmento ya no encajan.
            data.names = {k: v for k, v in prev.names.items() if k in {t.speaker for t in turns}}
            if prev.overrides:
                self.log(tr("Aviso: los hablantes se han vuelto a identificar; revisa los cambios hechos a mano."))
        data.save(job.work_dir)
        job.engines["speakers"] = {"engine": "sherpa-onnx", "models": speakers.MODEL_VERSION,
                                   "num_speakers": o.num_speakers}
        n = len(data.speaker_ids())
        self._set_stage(Stage.SPEAKERS, StageState.DONE, tr("{n} voz", n = n) if n == 1 else tr("{n} voces", n = n))

    def stage_translate(self) -> None:
        job = self.job
        targets = [] if job.options.media_only else job.effective_targets()
        if not targets:
            self._set_stage(Stage.TRANSLATE, StageState.SKIPPED, tr("Sin traducción"))
            return
        src_path = docs.effective_transcript_path(job)
        assert src_path is not None
        src_doc = SubtitleDocument.load_json(src_path)
        s = self.settings
        from mis.engines.translator import TranslationConfig, parse_glossary

        glossary = merge_glossaries(parse_glossary(s.glossary), parse_glossary(job.options.glossary))
        rec = job.stage(Stage.TRANSLATE)
        prev_keys: dict = dict(rec.info.get("keys", {}))
        # La huella depende solo del texto: corregir tiempos no obliga a retraducir.
        src_texts = [sg.text for sg in src_doc.segments]
        from mis.engines import nmt

        src_lang = job.original_language()
        engines = {lang: nmt.choose(s, src_lang, lang) for lang in targets}
        keys = {}
        for lang in targets:
            eng, model = engines[lang]
            if eng == nmt.ENGINE_NMT:
                keys[lang] = fingerprint("translate-nmt", src_texts, lang, model.repo, nmt.info(model).get("revision"),
                                         glossary, s.spellcheck_translations)
            elif eng in nmt.SENTENCE_LLM:  # huella propia: motor, modelo y digest del modelo en Ollama
                from mis.engines import llmtrans

                keys[lang] = fingerprint("translate-llm", src_texts, lang, eng, model.tag,
                                         llmtrans.LLMSentenceTranslator(s, model).digest(), glossary,
                                         s.spellcheck_translations)
            else:  # (misma huella que en versiones anteriores)
                keys[lang] = fingerprint("translate", src_texts, lang, s.ollama_model, glossary,
                                         s.translation_batch_size, s.spellcheck_translations)
        todo = [lang for lang in targets if Stage.TRANSLATE.value in self.forced
                or prev_keys.get(lang) != keys[lang] or not docs.translation_path(job, lang).exists()]
        overall = fingerprint(keys)
        if not todo:
            rec.info["keys"] = {**prev_keys, **keys}
            self._set_stage(Stage.TRANSLATE, StageState.DONE, tr("Reutilizado (") + ", ".join(languages.name(t) for t in targets) + ")", overall)
            return
        self._set_stage(Stage.TRANSLATE, StageState.RUNNING, tr("Traduciendo"), overall)
        llm_translator = None
        used: dict[str, str] = {}
        for n, lang in enumerate(todo, 1):
            self.cancel.raise_if_cancelled()
            eng, model = engines[lang]
            if eng == nmt.ENGINE_NMT:
                translator = nmt.NMTTranslator(s, model)
                translator.check_ready()
                label = model.label
            elif eng in nmt.SENTENCE_LLM:
                from mis.engines import llmtrans

                translator = llmtrans.LLMSentenceTranslator(s, model)
                translator.check_ready()
                label = model.label
            else:
                if llm_translator is None:
                    llm_translator = self.engines.translator()
                    llm_translator.check_ready(s.ollama_model)
                translator = llm_translator
                label = s.ollama_model
                if nmt.find(src_lang, lang) is not None and (s.translation_engines or {}).get(lang, "auto") == "auto":
                    self.log(tr("Consejo: para {v} hay un traductor especializado más fiel y rápido " "(Ajustes › Traducción › descargar).", v = languages.name(lang)))
            used[lang] = label
            self.log(tr("Traduciendo a {v} con {label} (local) — {v2} segmentos.", v = languages.name(lang), label = label, v2 = len(src_doc.segments)))
            cfg = TranslationConfig(
                model=s.ollama_model,
                source_lang=job.original_language(),
                target_lang=lang,
                batch_size=s.translation_batch_size,
                context_lines=s.translation_context_lines,
                temperature=s.translation_temperature,
                glossary=glossary,
                spellcheck=s.spellcheck_translations,
            )

            def prog(frac, text, n=n, lang=lang):
                label = f"{text} · {languages.name(lang)} ({n}/{len(todo)})"
                self.progress(frac, label)

            out_doc = translator.translate(src_doc, cfg, self.cancel, prog, self.log)
            edited = docs.translation_edited_path(job, lang)
            if edited.exists():
                bak = docs.archive_edits(edited)
                self.log(tr("Aviso: el texto de origen cambió; las correcciones previas de {v} se han apartado en {name}.", v = languages.name(lang), name = bak.name))
            out_doc.save_json(docs.translation_path(job, lang))
            flagged = sum(1 for sg in out_doc.segments if sg.flags)
            self.log(tr("Traducción a {v} lista", v = languages.name(lang)) + (tr("; {flagged} segmentos marcados para revisar.", flagged = flagged) if flagged else "."))
            prev_keys[lang] = keys[lang]
            rec.info["keys"] = prev_keys
            job.save()
        job.engines["translation"] = {"engine": "ollama", "model": s.ollama_model, "url": s.ollama_url,
                                      "by_language": {**job.engines.get("translation", {}).get("by_language", {}),
                                                      **used}}
        self._set_stage(Stage.TRANSLATE, StageState.DONE, ", ".join(languages.name(t) for t in targets), overall)

    # ------------------------------------------------------------------
    # 5. Exportación de subtítulos
    # ------------------------------------------------------------------
    def _speaker_labels(self, doc: SubtitleDocument) -> list[str | None] | None:
        if not self.job.options.speakers:
            return None
        from mis.engines import speakers

        return speakers.labels_for_job(self.job.work_dir, doc.segments)

    def _prepared(self, doc: SubtitleDocument) -> list[Segment]:
        s = self.settings
        segments = doc.segments
        labels = self._speaker_labels(doc) if self.job.options.speaker_in_subtitles else None
        if labels:
            segments = subfmt.with_speaker_prefixes(segments, labels)
        return subfmt.prepare_for_export(
            segments,
            max_chars=s.max_line_chars,
            max_lines=s.max_lines,
            split_long=s.split_long_segments,
            max_seconds=s.max_segment_seconds,
        )

    def _documents(self) -> list[tuple[str, str, SubtitleDocument]]:
        """(etiqueta de idioma, variante, documento) para original y traducciones."""
        job = self.job
        out = []
        orig = docs.load_transcript(job)
        if orig is None:
            raise MISError(tr("No hay transcripción disponible para exportar."))
        out.append((job.original_language() or "original", "original", orig))
        for lang in job.effective_targets():
            tdoc = docs.load_translation(job, lang)
            if tdoc is not None:
                if len(tdoc.segments) == len(orig.segments):
                    # Los tiempos de la traducción siguen a la transcripción (incluidas correcciones).
                    for t_seg, o_seg in zip(tdoc.segments, orig.segments):
                        t_seg.start, t_seg.end = o_seg.start, o_seg.end
                out.append((lang, "translated", tdoc))
        return out

    def stage_export(self) -> None:
        job = self.job
        if job.options.media_only:
            job.outputs = [o for o in job.outputs if o.variant not in SUBTITLE_VARIANTS]
            self._set_stage(Stage.EXPORT, StageState.SKIPPED, tr("No solicitado"))
            return
        self._set_stage(Stage.EXPORT, StageState.RUNNING, tr("Generando archivos"))
        stem = output_stem(job)
        job.outputs_dir.mkdir(parents=True, exist_ok=True)
        new_outputs: list[OutputFile] = []
        for lang, variant, doc in self._documents():
            prepared = self._prepared(doc)
            for kind in job.options.formats:
                path = job.outputs_dir / f"{stem}.{lang}.{kind}"
                try:
                    if kind == "srt":
                        text = subfmt.to_srt(prepared)
                    elif kind == "vtt":
                        text = subfmt.to_vtt(prepared)
                    elif kind == "txt":
                        text = subfmt.to_txt(doc.segments, speakers=self._speaker_labels(doc))
                    elif kind == "json":
                        data = doc.to_dict()
                        labels = self._speaker_labels(doc)
                        if labels:
                            for seg_d, who in zip(data["segments"], labels):
                                if who:
                                    seg_d["speaker"] = who
                        text = json.dumps(data, ensure_ascii=False, indent=1)
                    else:
                        continue
                    # BOM en SRT/TXT para que el Bloc de notas y algunos reproductores
                    # de Windows detecten bien los acentos.
                    encoding = "utf-8-sig" if kind in ("srt", "txt") else "utf-8"
                    path.write_text(text, encoding=encoding, newline="\r\n" if kind in ("srt", "txt") else "\n")
                except OSError as exc:
                    raise MISError(
                        tr("No se pueden escribir los archivos de salida."),
                        hint=tr("Comprueba los permisos de la carpeta de trabajo o elige otra en Ajustes."),
                        detail=str(exc),
                    ) from exc
                label = f"{kind.upper()} · {languages.name(lang) if lang != 'original' else 'Original'}"
                new_outputs.append(OutputFile(kind, job.rel(path), None if lang == "original" else lang, variant, label))
        job.outputs = [o for o in job.outputs if o.variant not in SUBTITLE_VARIANTS] + new_outputs
        job.save()
        self.log(tr("Exportados {v} archivos de subtítulos/texto.", v = len(new_outputs)))
        self._set_stage(Stage.EXPORT, StageState.DONE, tr("{v} archivos", v = len(new_outputs)))

    # ------------------------------------------------------------------
    # 6. Vídeo y audio finales
    # ------------------------------------------------------------------
    def stage_video(self) -> None:
        job = self.job
        o = job.options
        fmt = o.output_format if o.output_format in ff.FORMATS else "mp4"
        wanted = ["plain"] if o.media_only else [v for v in o.video_outputs if v in ("plain", "soft", "burn")]
        if not wanted:
            job.outputs = [x for x in job.outputs if x.variant not in VIDEO_VARIANTS]
            self._set_stage(Stage.VIDEO, StageState.SKIPPED, tr("No solicitado"))
            return
        if job.source_kind == SourceKind.SUBTITLES.value:
            self._set_stage(Stage.VIDEO, StageState.SKIPPED, tr("No hay vídeo de origen (solo subtítulos)"))
            return
        winfo = self._work_info()
        audio_fmt = ff.FORMATS[fmt].audio_only
        if not winfo["has_video"] and not audio_fmt:
            if o.media_only:
                raise MISError(tr("La fuente es solo audio: no se puede crear un {v}.", v = fmt.upper()),
                               hint=tr("Elige MP3, M4A o WAV en Opciones."))
            self._set_stage(Stage.VIDEO, StageState.SKIPPED, tr("La fuente es solo audio"))
            return
        if audio_fmt and not o.media_only:
            fmt = "mp4"  # en modo subtítulos solo se ofrecen formatos de vídeo
        work = job.work_media()
        assert work is not None
        stem = output_stem(job)
        duration = winfo["duration"]
        s = self.settings
        trim_tag = self._trim_tag()

        by_lang: dict = {}
        srt_files: dict[str, Path] = {}
        if "soft" in wanted or "burn" in wanted:
            for lang, variant, doc in self._documents():
                by_lang[lang] = (variant, doc)
                p = job.work_dir / f"video_{lang}.srt"
                p.write_text(subfmt.to_srt(self._prepared(doc)), encoding="utf-8")
                srt_files[lang] = p
        targets = job.effective_targets()
        burn_lang = ""
        if "burn" in wanted:
            burn_lang = o.burn_language or (targets[0] if targets else next(iter(by_lang)))
            if burn_lang not in by_lang:
                burn_lang = next(iter(by_lang))
        style = [s.burn_font, s.burn_font_size, s.burn_primary_color, s.burn_outline_color, s.burn_outline,
                 s.burn_box_background, s.burn_margin_v, s.burn_crf, s.burn_preset]
        if s.burn_position != "bottom":
            style.append(s.burn_position)  # (abajo: misma huella que en versiones anteriores)
        planned: list[tuple[str, Path, str]] = []
        ident = file_identity(work)
        if "plain" in wanted:
            planned.append(("plain", job.outputs_dir / f"{stem}{trim_tag}.{fmt}", fingerprint("plain", ident, fmt)))
        if "soft" in wanted:
            planned.append(("soft", job.outputs_dir / f"{stem}{trim_tag}.pistas.{fmt}",
                            fingerprint("soft", ident, {k: file_sha(v) for k, v in srt_files.items()}, fmt)))
        if "burn" in wanted:
            planned.append(("burn", job.outputs_dir / f"{stem}{trim_tag}.subtitulado-{burn_lang}.{fmt}",
                            fingerprint("burn", ident, file_sha(srt_files[burn_lang]), style, fmt)))
        key = fingerprint([p[2] for p in planned])
        if self._reusable(Stage.VIDEO, key, [p[1] for p in planned]):
            self._set_stage(Stage.VIDEO, StageState.DONE, tr("Reutilizado"))
            self._register_videos(planned, burn_lang, by_lang, fmt)
            return
        self._set_stage(Stage.VIDEO, StageState.RUNNING, tr("Generando"), key)
        for kind, dest, _k in planned:
            self.cancel.raise_if_cancelled()
            if kind == "plain":
                _p, reenc = ff.convert_media(self.fft, work, dest, fmt, duration, winfo["video_codec"],
                                             winfo["audio_codec"], winfo["has_video"], self.cancel, self.progress)
                how = "recodificado" if reenc else ("convertido" if audio_fmt else "copiado sin recodificar")
                self.log(f"{tr('Audio') if audio_fmt else tr('Vídeo')} {fmt.upper()} {how}.")
            elif kind == "burn":
                self.log(f"Incrustando subtítulos ({languages.name(burn_lang) if burn_lang != 'original' else 'original'}) "
                         f"en {fmt.upper()}. Requiere recodificar la imagen.")
                ff.burn_subtitles(self.fft, s, work, srt_files[burn_lang], dest, duration,
                                  winfo["audio_codec"], self.cancel, self.progress, fmt=fmt)
            else:
                default_lang = targets[0] if targets and targets[0] in by_lang else next(iter(by_lang))
                order = [default_lang] + [lng for lng in by_lang if lng != default_lang]
                tracks = [
                    ff.SubtitleTrack(
                        srt_files[lng],
                        None if lng == "original" else lng,
                        (languages.name(lng) if lng != "original" else "Original")
                        + (" (original)" if by_lang[lng][0] == "original" and lng != "original" else ""),
                        default=(lng == default_lang),
                    )
                    for lng in order
                ]
                self.log(tr("Añadiendo {v} pistas seleccionables ({v2}).", v = len(tracks), v2 = fmt.upper()))
                ff.mux_soft_subtitles(self.fft, work, tracks, dest, duration, winfo["video_codec"],
                                      winfo["audio_codec"], fmt, self.cancel, self.progress)
            self.log(tr("Generado: {name} ({v:.1f} MB)", name = dest.name, v = dest.stat().st_size / 1e6))
        self._register_videos(planned, burn_lang, by_lang, fmt)
        self._set_stage(Stage.VIDEO, StageState.DONE, ", ".join(p[1].name for p in planned))

    def _trim_tag(self) -> str:
        clip = self.job.clip_info()
        return f".recorte {_tag_time(clip['start'])}-{_tag_time(clip['end'])}" if clip else ""

    def _register_videos(self, planned, burn_lang, by_lang, fmt) -> None:
        job = self.job
        vids = []
        audio = ff.FORMATS[fmt].audio_only
        for kind, dest, _ in planned:
            ext = dest.suffix[1:]
            if kind == "plain":
                label = (f"Audio {ext.upper()}" if audio else f"Vídeo sin subtítulos ({ext.upper()})")
                if job.clip_info():
                    label += " · recortado"
                vids.append(OutputFile(ext, job.rel(dest), None, "plain", label))
            elif kind == "burn":
                label = f"Vídeo con subtítulos incrustados · " + (
                    languages.name(burn_lang) if burn_lang != "original" else "Original") + f" ({ext.upper()})"
                vids.append(OutputFile(ext, job.rel(dest), None if burn_lang == "original" else burn_lang, "burned", label))
            else:
                label = f"Vídeo con {len(by_lang)} pistas seleccionables ({ext.upper()})"
                vids.append(OutputFile(ext, job.rel(dest), None, "soft", label))
        job.outputs = [x for x in job.outputs if x.variant not in VIDEO_VARIANTS] + vids
        job.save()


VIDEO_VARIANTS = ("plain", "soft", "burned")
SUBTITLE_VARIANTS = ("original", "translated")


def _tag_time(seconds: float) -> str:
    """Marca de tiempo válida en nombres de archivo de Windows: 1h02m03s / 02m03s."""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}h{m:02d}m{sec:02d}s" if h else f"{m:02d}m{sec:02d}s"


def stage_summary(job: Job) -> list[tuple[str, str, str]]:
    return [(STAGE_LABELS[s], job.stage(s).state, job.stage(s).message) for s in STAGE_ORDER]


RunFn = Callable[[Job], bool]
