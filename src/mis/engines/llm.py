"""Proveedores de modelos de lenguaje para el análisis (texto e imagen).

- ``LocalLLM``: Ollama en este equipo (por defecto). Nada sale del ordenador.
- ``ExternalLLM``: API compatible con OpenAI (GPT u otros). Solo funciona con un
  ``ExternalConsent`` concedido por el usuario en la interfaz para un envío
  concreto: destino, modelo y volumen máximo de texto e imágenes. Cada petición
  descuenta de ese permiso; si se supera, se bloquea antes de conectar.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from mis.core.errors import DependencyError, NetworkPolicyError, TranslationError

log = logging.getLogger(__name__)

KEYRING_SERVICE = "MediaIntelligenceStudio"


@dataclass
class ExternalConsent:
    """Permiso de un solo uso para enviar datos a un proveedor externo."""

    host: str
    model: str
    job_id: str
    max_chars: int
    max_images: int
    granted_at: float = field(default_factory=time.time)
    valid_seconds: int = 6 * 3600
    used_chars: int = 0
    used_images: int = 0

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> "ExternalConsent":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def charge(self, host: str, model: str, chars: int, images: int) -> None:
        if host != self.host or model != self.model:
            raise NetworkPolicyError("El envío no coincide con el destino autorizado.", detail=f"{host}/{model}")
        if time.time() > self.granted_at + self.valid_seconds:
            raise NetworkPolicyError("La autorización de envío ha caducado.", hint="Vuelve a autorizar el envío.")
        if self.used_chars + chars > self.max_chars * 1.15 or self.used_images + images > self.max_images:
            raise NetworkPolicyError(
                "El envío supera lo autorizado y se ha bloqueado.",
                hint="Vuelve a lanzar el análisis externo y revisa el volumen que se va a enviar.",
                detail=f"texto {self.used_chars + chars}/{self.max_chars}, imágenes {self.used_images + images}/{self.max_images}",
            )
        self.used_chars += chars
        self.used_images += images


class LLM:
    name = "llm"
    model = ""
    external = False

    def chat_json(self, system: str, user: str, schema: dict | None = None, temperature: float = 0.2,
                  images: list[Path] | None = None) -> dict:
        raise NotImplementedError


def _b64(path: Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


class LocalLLM(LLM):
    external = False
    host = "localhost"

    def __init__(self, client, model: str) -> None:
        self.client = client  # OllamaClient
        self.model = model
        self.name = f"Ollama · {model}"

    def chat_json(self, system, user, schema=None, temperature=0.2, images=None):
        return self.client.chat_json(self.model, system, user, schema, temperature,
                                     images=[_b64(p) for p in images or []])

    def capabilities(self) -> list[str]:
        try:
            return list(self.client.show(self.model).get("capabilities", []))
        except Exception:
            return []


class ExternalLLM(LLM):
    external = True

    def __init__(self, base_url: str, model: str, api_key: str, consent: ExternalConsent | None,
                 timeout: float = 180) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.consent = consent
        self.timeout = timeout
        self.host = (urlparse(self.base_url).hostname or "").lower()
        self.name = f"{self.host} · {model}"

    def chat_json(self, system, user, schema=None, temperature=0.2, images=None):
        if self.consent is None:
            raise NetworkPolicyError("No hay autorización para enviar datos a un proveedor externo.")
        if urlparse(self.base_url).scheme != "https":
            raise NetworkPolicyError("Los proveedores externos deben usar HTTPS.", detail=self.base_url)
        images = images or []
        self.consent.charge(self.host, self.model, len(system) + len(user), len(images))
        content: list | str = user
        if images:
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{_b64(p)}"}} for p in images
            ]
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        req = urllib.request.Request(self.base_url + "/chat/completions", data=json.dumps(payload).encode(),
                                     method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {self.api_key}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:1500]
            if exc.code in (401, 403):
                raise DependencyError("El proveedor externo ha rechazado la clave de acceso.",
                                      hint="Revisa la clave en Ajustes › Proveedor externo.", detail=body) from exc
            raise TranslationError("El proveedor externo ha devuelto un error.", detail=f"HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise DependencyError("No se puede contactar con el proveedor externo.", detail=str(exc)) from exc
        text = data["choices"][0]["message"]["content"]
        try:
            return json.loads(text)
        except ValueError as exc:
            raise TranslationError("Respuesta no válida del proveedor externo.", detail=text[:1500]) from exc


# ---------------------------------------------------------------------------
# Clave de acceso: almacén de credenciales de Windows (keyring), nunca en ajustes
# ---------------------------------------------------------------------------

_session_keys: dict[str, str] = {}


def get_api_key(account: str) -> str:
    if account in _session_keys:
        return _session_keys[account]
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, account) or ""
    except Exception:
        return ""


def set_api_key(account: str, key: str, persist: bool = True) -> bool:
    """Guarda la clave. Devuelve True si quedó en el almacén seguro del sistema."""
    _session_keys[account] = key
    if not persist:
        return False
    try:
        import keyring

        if key:
            keyring.set_password(KEYRING_SERVICE, account, key)
        else:
            try:
                keyring.delete_password(KEYRING_SERVICE, account)
            except Exception:
                pass
        return True
    except Exception:
        log.warning("Almacén de credenciales no disponible; la clave solo se recuerda en esta sesión.")
        return False
