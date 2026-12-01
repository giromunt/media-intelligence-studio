"""Diagnóstico de dependencias (se ejecuta en segundo plano)."""

from __future__ import annotations
from mis.i18n import tr

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from mis.core.config import Settings
from mis.engines import diagnostics as diag
from mis.ui.theme import C

STATUS_TEXT = {diag.OK: tr("Correcto"), diag.WARN: tr("Aviso"), diag.ERROR: tr("Problema")}
STATUS_COLOR = {diag.OK: C["ok"], diag.WARN: "#8A6A00", diag.ERROR: C["error"]}


class DiagnosticsRunner(QObject):
    done = Signal(list)

    def run(self, settings: Settings) -> None:
        def work():
            try:
                checks = diag.run_all(settings)
            except Exception as exc:  # pragma: no cover
                checks = [diag.Check("diag", tr("Diagnóstico"), diag.ERROR, message=str(exc))]
            self.done.emit(checks)

        threading.Thread(target=work, daemon=True).start()


class DiagnosticsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None, checks: list | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle(tr("Diagnóstico"))
        from mis.ui.layout import cap_to_screen, fit_to_screen

        cap_to_screen(self)
        fit_to_screen(self, 860, 520)
        lay = QVBoxLayout(self)
        self.summary = QLabel(tr("Comprobando herramientas…"))
        self.summary.setObjectName("SectionTitle")
        lay.addWidget(self.summary)
        sub = QLabel(tr("Comprobación local de FFmpeg, yt-dlp, Whisper y Ollama. No se envía nada fuera del equipo."))
        sub.setObjectName("Muted")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Componente"), tr("Estado"), tr("Versión"), tr("Detalle")])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setWordWrap(True)
        hh = self.tree.header()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tree, 1)
        btns = QHBoxLayout()
        copy = QPushButton(tr("Copiar informe"))
        copy.clicked.connect(self._copy)
        btns.addWidget(copy)
        btns.addStretch(1)
        self.again = QPushButton(tr("Volver a comprobar"))
        self.again.clicked.connect(self.start)
        close = QPushButton(tr("Cerrar"))
        close.setProperty("kind", "primary")
        close.clicked.connect(self.accept)
        btns.addWidget(self.again)
        btns.addWidget(close)
        lay.addLayout(btns)
        self.runner = DiagnosticsRunner()
        self.runner.done.connect(self.show_checks)
        self.checks: list = []
        if checks is not None:
            self.show_checks(checks)
        else:
            self.start()

    def start(self) -> None:
        self.again.setEnabled(False)
        self.summary.setText(tr("Comprobando herramientas… (Whisper puede tardar unos segundos)"))
        self.tree.clear()
        self.runner.run(self.settings)

    def show_checks(self, checks: list) -> None:
        self.checks = checks
        self.again.setEnabled(True)
        self.summary.setText(diag.summary(checks))
        self.tree.clear()
        for c in checks:
            detail = "\n".join(x for x in (c.message, c.hint, c.path) if x)
            it = QTreeWidgetItem([c.name, STATUS_TEXT.get(c.status, c.status), c.version, detail])
            it.setForeground(1, QColor(STATUS_COLOR.get(c.status, C["ink"])))
            f = it.font(1)
            f.setBold(True)
            it.setFont(1, f)
            it.setToolTip(3, detail)
            self.tree.addTopLevelItem(it)

    def _copy(self) -> None:
        lines = [diag.summary(self.checks)]
        for c in self.checks:
            lines.append(f"- {c.name}: {STATUS_TEXT.get(c.status)} {c.version} {c.message} {c.hint} {c.path}".strip())
        QGuiApplication.clipboard().setText("\n".join(lines))
