"""Errores con mensaje comprensible para el usuario final.

Las capas de motores y pipeline lanzan ``MISError`` (o subclases) con un texto en
castellano y una sugerencia accionable. Los detalles técnicos (stderr, trazas)
viajan aparte en ``detail`` y solo se muestran en el registro.
"""

from __future__ import annotations


class MISError(Exception):
    def __init__(self, message: str, hint: str = "", detail: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.detail = detail

    def to_dict(self) -> dict:
        return {"message": self.message, "hint": self.hint, "detail": self.detail}


class DependencyError(MISError):
    """Falta una herramienta externa (FFmpeg, Whisper, yt-dlp, Ollama...)."""


class DownloadError(MISError):
    pass


class TranscriptionError(MISError):
    pass


class TranslationError(MISError):
    pass


class ExportError(MISError):
    pass


class CancelledError(MISError):
    def __init__(self, message: str = "Operación cancelada por el usuario.") -> None:
        super().__init__(message)


class NetworkPolicyError(MISError):
    """Se ha intentado contactar con un servicio externo no autorizado."""
