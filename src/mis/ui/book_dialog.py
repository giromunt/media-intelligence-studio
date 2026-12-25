"""Diálogo «Traducir libro» (EPUB): idioma original, destino(s) y glosario."""

from __future__ import annotations
from mis.i18n import tr

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from mis.core import languages
from mis.core.config import Settings
from mis.jobs.model import JobOptions
from mis.ui.layout import fit_to_screen, scrollable

TARGETS = ["es", "ca", "en", "fr", "de", "it", "pt"]


def book_summary(path: str) -> dict:
    """Título, idioma y tamaño del libro para orientar al usuario (o el motivo por el que no se puede abrir)."""
    from mis.core.errors import MISError
    from mis.engines import epub

    try:
        b = epub.Book(Path(path))
    except MISError as exc:
        return {"error": f"{exc.message} {exc.hint}".strip()}
    try:
        return {"title": b.title, "author": b.author, "language": b.language,
                "words": sum(len(u.plain.split()) for u in b.units), "units": len(b.units)}
    finally:
        b.close()


def estimate(settings: Settings, src: str | None, tgt: str, words: int) -> str:
    """Motor que se usará y orden de magnitud del tiempo en CPU (orientativo)."""
    from mis.engines import nmt

    engine, model = nmt.choose(settings, src, tgt, books=True)
    if engine == nmt.ENGINE_NMT:
        return tr("{label}: rápido (minutos).", label = model.label)
    hours = max(1, round(words / 10000))  # ~10.000 palabras por hora con un modelo de 4B en CPU (orientativo)
    extra = ""
    if nmt.find(src, tgt) is not None:
        extra = tr(" Con el traductor Aina (Ajustes › Traducción) serían minutos.")
    return tr("{ollama_model}: lento en CPU, del orden de {hours} h; se puede cancelar y reanudar.{extra}", ollama_model = settings.ollama_model, hours = hours, extra = extra)


class BookDialog(QDialog):
    def __init__(self, settings: Settings, books: list[str] | None = None, parent=None, edit_job=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.edit_job = edit_job
        self.books = [edit_job.source] if edit_job is not None else list(books or [])
        self.result_options: JobOptions | None = None
        self.setWindowTitle(tr("Traducir libro") if edit_job is None else tr("Opciones del libro"))
        outer = QVBoxLayout(self)
        content = QWidget()
        root = QVBoxLayout(content)
        outer.addWidget(scrollable(content), 1)

        self.infos = [book_summary(b) for b in self.books]
        box = QGroupBox(tr("Libro") if len(self.books) == 1 else tr("{v} libros", v = len(self.books)))
        bl = QVBoxLayout(box)
        for path, info in zip(self.books, self.infos):
            if "error" in info:
                text = f"<b>{Path(path).name}</b><br/>⚠ {info['error']}"
            else:
                text = (f"<b>{info['title'] or Path(path).name}</b>" + (f" — {info['author']}" if info["author"] else "")
                        + f"<br/>{languages.name(info['language'])} · unas {info['words']:,} palabras".replace(",", "."))
            lab = QLabel(text)
            lab.setWordWrap(True)
            bl.addWidget(lab)
        root.addWidget(box)

        form_box = QGroupBox(tr("Traducción"))
        form = QFormLayout(form_box)
        self.src = QComboBox()
        self.src.addItem(tr("El que indica el libro"), None)
        for lang in languages.LANGUAGES:
            self.src.addItem(lang.name, lang.code)
        self.src.currentIndexChanged.connect(self._refresh)
        form.addRow(tr("Idioma original"), self.src)
        tw = QWidget()
        grid = QGridLayout(tw)
        grid.setContentsMargins(0, 0, 0, 0)
        self.targets: dict[str, QCheckBox] = {}
        for i, code in enumerate(TARGETS):
            cb = QCheckBox(languages.name(code))
            cb.toggled.connect(self._refresh)
            self.targets[code] = cb
            grid.addWidget(cb, i // 4, i % 4)
        form.addRow(tr("Traducir a"), tw)
        self.hint = QLabel()
        self.hint.setObjectName("Muted")
        self.hint.setWordWrap(True)
        form.addRow("", self.hint)
        self.glossary = QPlainTextEdit()
        self.glossary.setPlaceholderText(tr("Glosario opcional, uno por línea: término = traducción\n"
                                         "(nombres de personajes o lugares que deben traducirse siempre igual)"))
        self.glossary.setFixedHeight(72)
        form.addRow(tr("Glosario"), self.glossary)
        root.addWidget(form_box)

        note = QLabel(tr("Se conserva el formato del libro: capítulos, índice, estilos, imágenes, cursivas y enlaces. "
                      "El original no se modifica y todo se hace en este equipo. Los libros con DRM no se pueden "
                      "traducir. Es una traducción automática: conviene revisarla antes de darla por buena."))
        note.setObjectName("Faint")
        note.setWordWrap(True)
        root.addWidget(note)
        root.addStretch(1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_btn.setText(tr("Traducir") if edit_job is None else tr("Guardar y traducir"))
        self.ok_btn.setProperty("kind", "primary")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancelar"))
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)

        opts = edit_job.options if edit_job is not None else JobOptions.from_dict(settings.last_options or {})
        if edit_job is not None:
            self.src.setCurrentIndex(max(0, self.src.findData(opts.source_language)))
            self.glossary.setPlainText(opts.glossary)
        declared = {i.get("language") for i in self.infos if "error" not in i}
        for code, cb in self.targets.items():
            cb.setChecked(code in opts.target_languages and code not in declared)
        self._refresh()
        fit_to_screen(self, 640, 560)

    def valid_books(self) -> list[str]:
        return [b for b, i in zip(self.books, self.infos) if "error" not in i]

    def _source_lang(self, info: dict) -> str | None:
        return self.src.currentData() or info.get("language")

    def _refresh(self) -> None:
        chosen = [c for c, cb in self.targets.items() if cb.isChecked()]
        infos = [i for i in self.infos if "error" not in i]
        lines = []
        for code in chosen:
            for info in infos[:1]:
                words = sum(i["words"] for i in infos)
                lines.append(f"{languages.name(code)} — " + estimate(self.settings, self._source_lang(info), code, words))
        self.hint.setText("\n".join(lines) if lines else tr("Elige al menos un idioma."))
        self.ok_btn.setEnabled(bool(chosen) and bool(infos))

    def _accept(self) -> None:
        chosen = [c for c, cb in self.targets.items() if cb.isChecked()]
        same = [i for i in self.infos if "error" not in i and self._source_lang(i) in chosen]
        if same:
            QMessageBox.warning(self, tr("Traducir libro"),
                                tr("«{v}» ya está en {v2}. " "Quita ese idioma o indica el idioma original correcto.", v = same[0]['title'], v2 = languages.name(self._source_lang(same[0]))))
            return
        self.result_options = JobOptions(mode="subtitles", source_language=self.src.currentData(),
                                         target_languages=chosen, glossary=self.glossary.toPlainText().strip(),
                                         formats=[], video_outputs=[])
        self.accept()
