"""Modelo de lenguaje local para el análisis (texto e imágenes) vía Ollama.

Solo se admiten servicios de este equipo (ver ``core/netpolicy``): la
transcripción, las capturas y los resúmenes no salen del ordenador.
"""

from __future__ import annotations
from mis.i18n import tr

import base64
import logging
from pathlib import Path

from mis.core.errors import DependencyError
from mis.engines.translator import OllamaClient

log = logging.getLogger(__name__)


class LocalLLM:
    external = False

    def __init__(self, client: OllamaClient, model: str) -> None:
        self.client = client
        self.model = model
        self.name = f"{model} (local)"

    def chat_json(self, system: str, user: str, schema: dict | None = None, temperature: float = 0.2,
                  images: list[Path] | None = None) -> dict:
        b64 = [base64.b64encode(Path(p).read_bytes()).decode("ascii") for p in images or []]
        return self.client.chat_json(self.model, system, user, schema, temperature, images=b64 or None,
                                     num_ctx=16384 if not b64 else 8192)

    def capabilities(self) -> list[str]:
        """Capacidades declaradas por Ollama; lista vacía si la versión no lo informa."""
        try:
            return list(self.client.show(self.model).get("capabilities") or [])
        except DependencyError:
            raise
        except Exception:  # Ollama antiguo: no bloquear por no saberlo
            log.debug("No se pudieron leer las capacidades de %s", self.model, exc_info=True)
            return []

    def ensure_installed(self) -> None:
        names = self.client.models()
        if self.model not in names and f"{self.model}:latest" not in names:
            raise DependencyError(
                tr("El modelo «{model}» no está instalado en Ollama.", model = self.model),
                hint=tr("Instálalo con «ollama pull {model}» o elige otro en Ajustes › Análisis.", model = self.model),
            )

    def ensure_vision(self) -> None:
        caps = self.capabilities()
        if caps and "vision" not in caps:
            raise DependencyError(
                tr("El modelo «{model}» no puede analizar imágenes.", model = self.model),
                hint=tr("Elige un modelo con visión en Ajustes › Análisis (gemma3:4b la tiene) "
                     "o desactiva «Describir las capturas con IA»."),
            )
