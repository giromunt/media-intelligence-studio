"""Política de red para servicios de IA.

En la versión 0.1 solo se permite hablar con servicios de IA que se ejecutan en
el propio equipo (Ollama en localhost). Cualquier otra dirección se rechaza
antes de abrir la conexión, de modo que ningún texto de la transcripción sale
del ordenador. Los proveedores externos llegarán en versiones posteriores con
consentimiento explícito por envío.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from mis.core.errors import NetworkPolicyError

LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}


def is_local_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if host in LOCAL_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def ensure_local_ai_endpoint(url: str) -> None:
    if not is_local_url(url):
        raise NetworkPolicyError(
            "La dirección del motor de IA no es local y el envío a servicios externos está desactivado.",
            hint="Usa una dirección de este equipo (p. ej. http://127.0.0.1:11434). "
            "Los proveedores externos requerirán autorización expresa en una versión posterior.",
            detail=url,
        )
