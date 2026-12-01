"""Comparar la traducción actual con la del otro motor (Aina ↔ modelo de Ollama).

Traduce solo las frases elegidas con el motor alternativo, las muestra al lado
de la traducción actual y deja escoger cuáles adoptar. Todo en local.
"""

from __future__ import annotations
from mis.i18n import tr

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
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
from mis.subtitles.formats import format_clock
from mis.subtitles.model import Segment, SubtitleDocument
from mis.ui.layout import fit_to_screen

MAX_ROWS = 60


def alternative(settings: Settings, src: str | None, lang: str, current_engine: str | None):
    """(nombre, fábrica de traductor) del motor alternativo, o (None, motivo)."""
    from mis.engines import nmt

    m = nmt.find(src, lang)
    if current_engine == "nmt":
        from mis.engines.translator import Translator

        return tr("{ollama_model} (Ollama)", ollama_model = settings.ollama_model), lambda: Translator(settings)
    if m is None:
        return None, tr("No hay traductor especializado de {v} a {v2}.", v = languages.name(src or ''), v2 = languages.name(lang))
    if not nmt.model_ready(m):
        return None, tr("Para comparar, descarga «{label}» en Ajustes › Traducción.", label = m.label)
    return m.label, lambda: nmt.NMTTranslator(settings, m)


class _Run(QThread):
    done = Signal(object, str)

    def __init__(self, factory, doc: SubtitleDocument, cfg, parent=None) -> None:
        super().__init__(parent)
        self.factory, self.doc, self.cfg, self.token = factory, doc, cfg, CancelToken()

    def run(self) -> None:
        from mis.core.errors import CancelledError, MISError

        try:
            engine = self.factory()
            engine.check_ready(self.cfg.model) if hasattr(engine, "check_ready") else None
            out = engine.translate(self.doc, self.cfg, self.token)
            self.done.emit([s.text for s in out.segments], "")
        except CancelledError:
            self.done.emit(None, "")
        except MISError as exc:
            self.done.emit(None, tr("{message}\n{hint}", message = exc.message, hint = exc.hint))
        except Exception as exc:  # noqa: BLE001 - sin trazas al usuario
            self.done.emit(None, tr("No se ha podido traducir ({name__}).", name__ = type(exc).__name__))


class CompareDialog(QDialog):
    def __init__(self, settings: Settings, src_lang: str | None, lang: str, engine_name: str, factory,
                 rows: list[int], originals: list[Segment], current: list[str], offset: float = 0.0,
                 glossary=None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Comparar traducciones"))
        self.rows = rows
        self.chosen: dict[int, str] = {}
        lay = QVBoxLayout(self)
        self.info = QLabel(tr("Traduciendo {v} frases con {engine_name}…", v = len(rows), engine_name = engine_name))
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.table = QTableWidget(len(rows), 4)
        self.table.setHorizontalHeaderLabels([tr("Minuto"), tr("Original"), tr("Actual"), engine_name])
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for c in (1, 2, 3):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)
        for k, (seg, cur) in enumerate(zip(originals, current)):
            for c, text in enumerate((format_clock(seg.start + offset), seg.text, cur)):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(k, c, it)
            alt = QTableWidgetItem("…")
            alt.setFlags((alt.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsEditable)
            alt.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(k, 3, alt)
        lay.addWidget(self.table, 1)
        hint = QLabel(tr("Marca las frases en las que prefieres la alternativa. Podrás retocarlas después en el Editor."))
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
        self._run = _Run(factory, SubtitleDocument(list(originals), src_lang), cfg, self)
        self._run.done.connect(self._done)
        self._run.start()
        fit_to_screen(self, 1100, 640)

    def _done(self, texts, message: str) -> None:
        if texts is None:
            self.info.setText(message or tr("Comparación cancelada."))
            return
        self.table.blockSignals(True)
        for k, t in enumerate(texts):
            it = self.table.item(k, 3)
            it.setText(t)
            if t.strip() == (self.table.item(k, 2).text() or "").strip():
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                it.setData(Qt.ItemDataRole.CheckStateRole, None)
        self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        same = sum(1 for k, t in enumerate(texts) if t.strip() == (self.table.item(k, 2).text() or "").strip())
        self.info.setText(tr("{v} frases traducidas", v = len(texts)) + (tr("; {same} coinciden con la actual.", same = same) if same else "."))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

    def _accept(self) -> None:
        for k, row in enumerate(self.rows):
            it = self.table.item(k, 3)
            if it.flags() & Qt.ItemFlag.ItemIsUserCheckable and it.checkState() == Qt.CheckState.Checked:
                self.chosen[row] = it.text()
        self.accept()

    def reject(self) -> None:
        if self._run.isRunning():
            self._run.token.cancel()
            self._run.wait(30000)
        super().reject()
