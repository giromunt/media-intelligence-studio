"""Comparar la traducción actual con la de otros motores (Aina, Gemma, TranslateGemma, SalamandraTA).

Traduce solo las frases elegidas con cada motor marcado, **de uno en uno** (cada
modelo sale de la memoria antes de cargar el siguiente), y muestra una columna por
motor con el tiempo sin contar la carga y si ha corrido en CPU o en GPU. En cada
fila se elige la mejor; lo elegido se aplica en el Editor como una edición más
(se puede deshacer). Todo en local.
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from mis.core import languages
from mis.core.cancel import CancelToken
from mis.core.config import Settings
from mis.i18n import tr
from mis.subtitles.formats import format_clock
from mis.subtitles.model import Segment, SubtitleDocument
from mis.ui.layout import fit_to_screen

MAX_ROWS = 60
GPU_HINT = ("Ha corrido en CPU. Ollama no usa la gráfica integrada de AMD (Radeon) si no existe la variable de entorno "
            "OLLAMA_IGPU_ENABLE=1.")


def alternatives(settings: Settings, src: str | None, lang: str, current_engine: str | None) -> list[dict]:
    """Motores con los que se puede comparar (sin el actual).

    Cada uno: ``{"key", "name", "factory", "ok", "why"}``. ``ok`` es falso si falta
    descargar el modelo; ``why`` lo explica.
    """
    from mis.engines import llmtrans, nmt
    from mis.engines.translator import Translator

    out = []
    m = nmt.find(src, lang)
    if m is not None:
        ok = nmt.model_ready(m) and nmt.package_available()
        out.append({"key": nmt.ENGINE_NMT, "name": m.label, "factory": lambda m=m: nmt.NMTTranslator(settings, m),
                    "ok": ok, "why": "" if ok else tr("Descarga «{label}» en Ajustes › Traducción.", label=m.label)})
    out.append({"key": nmt.ENGINE_LLM, "name": tr("{ollama_model} (Ollama)", ollama_model=settings.ollama_model),
                "factory": lambda: Translator(settings), "ok": True, "why": ""})
    if lang in llmtrans.TARGETS:
        for eng in nmt.SENTENCE_LLM:
            lm = llmtrans.model_for(settings, eng)
            ok = llmtrans.is_installed(settings, lm)
            out.append({"key": eng, "name": lm.label,
                        "factory": lambda lm=lm: llmtrans.LLMSentenceTranslator(settings, lm), "ok": ok,
                        "why": "" if ok else tr("Descarga {label} en Ajustes › Traducción.", label=lm.label)})
    return [e for e in out if e["key"] != current_engine]


def alternative(settings: Settings, src: str | None, lang: str, current_engine: str | None):
    """(nombre, fábrica) del motor alternativo clásico (Aina ↔ Gemma), o (None, motivo)."""
    from mis.engines import nmt

    if current_engine == "nmt":
        from mis.engines.translator import Translator

        return tr("{ollama_model} (Ollama)", ollama_model=settings.ollama_model), lambda: Translator(settings)
    m = nmt.find(src, lang)
    if m is None:
        return None, tr("No hay traductor especializado de {v} a {v2}.", v=languages.name(src or ''),
                        v2=languages.name(lang))
    if not nmt.model_ready(m):
        return None, tr("Para comparar, descarga «{label}» en Ajustes › Traducción.", label=m.label)
    return m.label, lambda: nmt.NMTTranslator(settings, m)


# --- carga, tiempo y memoria de cada motor -------------------------------------

def _kind(engine) -> str:
    from mis.engines import llmtrans, nmt

    if isinstance(engine, nmt.NMTTranslator):
        return "nmt"
    if isinstance(engine, llmtrans.LLMSentenceTranslator):
        return "sentence"
    return "ollama"


def _warm(engine, settings: Settings) -> None:
    """Carga el modelo antes de medir (la carga no cuenta en el tiempo)."""
    from mis.engines import llmtrans

    kind = _kind(engine)
    if kind == "nmt":
        engine.translate_texts(["Hello."])
    elif kind == "ollama":
        llmtrans.Ollama(settings.ollama_url, timeout=600).chat(settings.ollama_model, "Hello.")


def _processor(engine, settings: Settings) -> str:
    from mis.engines import llmtrans

    kind = _kind(engine)
    if kind == "nmt":
        return "CPU"  # CTranslate2 en int8, siempre en CPU
    if kind == "sentence":
        return engine.stats.get("processor", "")
    return llmtrans.Ollama(settings.ollama_url, timeout=10).processor(settings.ollama_model)


def _unload(engine, settings: Settings) -> None:
    """Saca el modelo de la memoria antes de cargar el siguiente."""
    from mis.engines import llmtrans, nmt

    kind = _kind(engine)
    if kind == "nmt":
        with nmt._LOCK:
            nmt._CACHE.clear()
    elif kind == "sentence":
        engine.unload()
    else:
        llmtrans.Ollama(settings.ollama_url, timeout=60).unload(settings.ollama_model)


class _Run(QThread):
    """Traduce con cada motor, de uno en uno."""

    result = Signal(int, object, str, str, bool)  # índice, textos | None, cabecera, error, Ollama en CPU

    def __init__(self, settings: Settings, engines: list[tuple[str, object]], doc: SubtitleDocument, cfg,
                 parent=None) -> None:
        super().__init__(parent)
        self.settings, self.engines, self.doc, self.cfg, self.token = settings, engines, doc, cfg, CancelToken()

    def run(self) -> None:
        from mis.core.errors import CancelledError, MISError

        for k, (name, factory) in enumerate(self.engines):
            if self.token.cancelled:
                self.result.emit(k, None, name, "", False)
                continue
            engine = None
            res = (k, None, name, "", False)
            try:
                engine = factory()
                if hasattr(engine, "check_ready"):
                    engine.check_ready(self.cfg.model)
                _warm(engine, self.settings)
                t0 = time.monotonic()
                out = engine.translate(self.doc, self.cfg, self.token)
                secs = time.monotonic() - t0
                if _kind(engine) == "sentence":
                    secs = engine.stats.get("secs", secs)  # sin la petición de carga
                proc = _processor(engine, self.settings)
                head = f"{name}\n" + tr("{v} s", v=f"{secs:.1f}".replace(".", ",")) + (f" · {proc}" if proc else "")
                res = (k, [s.text for s in out.segments], head, "", _kind(engine) != "nmt" and proc == "CPU")
            except CancelledError:
                pass
            except MISError as exc:
                res = (k, None, name, tr("{message}\n{hint}", message=exc.message, hint=exc.hint), False)
            except Exception as exc:  # noqa: BLE001 - sin trazas al usuario
                res = (k, None, name, tr("No se ha podido traducir ({name__}).", name__=type(exc).__name__), False)
            finally:
                if engine is not None:  # fuera de la memoria antes de cargar el siguiente
                    try:
                        _unload(engine, self.settings)
                    except Exception:  # noqa: BLE001
                        pass
            self.result.emit(*res)


class EnginePicker(QDialog):
    """Qué motores comparar (los que no están descargados aparecen desactivados)."""

    def __init__(self, engines: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Otra traducción"))
        lay = QVBoxLayout(self)
        lab = QLabel(tr("Marca los motores con los que quieres comparar. Se ejecutan de uno en uno."))
        lab.setWordWrap(True)
        lay.addWidget(lab)
        self.boxes: list[tuple[QCheckBox, dict]] = []
        for e in engines:
            cb = QCheckBox(e["name"])
            cb.setEnabled(e["ok"])
            cb.setChecked(e["ok"] and len([x for x in engines if x["ok"]]) == 1)
            if not e["ok"]:
                cb.setToolTip(e["why"])
                cb.setText(f"{e['name']} — {e['why']}")
            self.boxes.append((cb, e))
            lay.addWidget(cb)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Comparar"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        for cb, _e in self.boxes:
            cb.toggled.connect(self._update)
        self._update()

    def _update(self) -> None:
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.selected()))

    def selected(self) -> list[dict]:
        return [e for cb, e in self.boxes if cb.isChecked()]


class CompareDialog(QDialog):
    """Una columna por motor; en cada fila se marca la traducción preferida.

    ``engines`` puede ser una lista de ``(nombre, fábrica)`` o, como antes, el nombre
    de un único motor con su fábrica en ``factory``.
    """

    FIRST = 3  # columnas: minuto, original, actual, motores…

    def __init__(self, settings: Settings, src_lang: str | None, lang: str, engines, factory=None,
                 rows: list[int] | None = None, originals: list[Segment] | None = None,
                 current: list[str] | None = None, offset: float = 0.0, glossary=None, parent=None) -> None:
        super().__init__(parent)
        if isinstance(engines, str):
            engines = [(engines, factory)]
        self.engines = list(engines)
        self.setWindowTitle(tr("Comparar traducciones"))
        self.rows = list(rows or [])
        originals, current = list(originals or []), list(current or [])
        self.chosen: dict[int, str] = {}
        self._pending = len(self.engines)
        self._results: dict[int, list[str]] = {}
        lay = QVBoxLayout(self)
        names = ", ".join(n for n, _f in self.engines)
        self.info = QLabel(tr("Traduciendo {v} frases con {engine_name}…", v=len(self.rows), engine_name=names))
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.table = QTableWidget(len(self.rows), self.FIRST + len(self.engines))
        self.table.setHorizontalHeaderLabels([tr("Minuto"), tr("Original"), tr("Actual")] + [n for n, _f in self.engines])
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for c in range(1, self.table.columnCount()):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)
        for k, (seg, cur) in enumerate(zip(originals, current)):
            for c, text in enumerate((format_clock(seg.start + offset), seg.text, cur)):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(k, c, it)
            for j in range(len(self.engines)):
                alt = QTableWidgetItem("…")
                alt.setFlags(alt.flags() & ~Qt.ItemFlag.ItemIsEditable & ~Qt.ItemFlag.ItemIsUserCheckable)
                self.table.setItem(k, self.FIRST + j, alt)
        self.table.itemChanged.connect(self._one_per_row)
        lay.addWidget(self.table, 1)
        hint = QLabel(tr("En cada fila, marca la traducción que prefieras (solo una). Sin marcar se queda la actual. "
                         "Podrás retocarlas y deshacer el cambio en el Editor."))
        hint.setObjectName("Faint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Usar las marcadas"))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        from mis.engines.translator import TranslationConfig

        cfg = TranslationConfig(model=settings.ollama_model, source_lang=src_lang, target_lang=lang,
                                batch_size=settings.translation_batch_size,
                                context_lines=settings.translation_context_lines,
                                temperature=settings.translation_temperature, glossary=list(glossary or []),
                                spellcheck=False)
        self._run = _Run(settings, self.engines, SubtitleDocument(list(originals), src_lang), cfg, self)
        self._run.result.connect(self._done_one)
        self._run.start()
        fit_to_screen(self, 1100 + 220 * max(0, len(self.engines) - 1), 640)

    def _done_one(self, j: int, texts, header: str, message: str, ollama_cpu: bool = False) -> None:
        col = self.FIRST + j
        self._pending -= 1
        hdr = QTableWidgetItem(header)
        if ollama_cpu:
            hdr.setToolTip(tr(GPU_HINT))
        self.table.setHorizontalHeaderItem(col, hdr)
        self.table.blockSignals(True)
        if texts is None:
            for k in range(self.table.rowCount()):
                self.table.item(k, col).setText("—")
            if message:
                self._errors = getattr(self, "_errors", []) + [f"{self.engines[j][0]}: {message}"]
        else:
            self._results[j] = texts
            for k, t in enumerate(texts):
                it = self.table.item(k, col)
                it.setText(t)
                if t.strip() and t.strip() != (self.table.item(k, 2).text() or "").strip():
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        if self._pending > 0:
            return
        same = {j: sum(1 for k, t in enumerate(ts) if t.strip() == (self.table.item(k, 2).text() or "").strip())
                for j, ts in self._results.items()}
        parts = [tr("{v} frases traducidas", v=len(self.rows))]
        if len(self.engines) == 1 and same.get(0):
            parts.append(tr("; {same} coinciden con la actual.", same=same[0]))
        text = "".join(parts) + ("" if parts[-1].endswith(".") else ".")
        if getattr(self, "_errors", None):
            text += "\n" + "\n".join(self._errors)
        self.info.setText(text)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self._results))

    def _one_per_row(self, item: QTableWidgetItem) -> None:
        """Como botones de opción: marcar una alternativa desmarca las otras de la fila."""
        if item.column() < self.FIRST or item.checkState() != Qt.CheckState.Checked:
            return
        self.table.blockSignals(True)
        for c in range(self.FIRST, self.table.columnCount()):
            other = self.table.item(item.row(), c)
            if c != item.column() and other is not None and other.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                other.setCheckState(Qt.CheckState.Unchecked)
        self.table.blockSignals(False)

    def _accept(self) -> None:
        for k, row in enumerate(self.rows):
            for c in range(self.FIRST, self.table.columnCount()):
                it = self.table.item(k, c)
                if it.flags() & Qt.ItemFlag.ItemIsUserCheckable and it.checkState() == Qt.CheckState.Checked:
                    self.chosen[row] = it.text()
                    break
        self.accept()

    def reject(self) -> None:
        if self._run.isRunning():
            self._run.token.cancel()
            self._run.wait(30000)
        super().reject()
