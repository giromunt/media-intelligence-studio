"""Conexiones HTTPS con los certificados del sistema.

Python en Windows solo confía en las autoridades raíz que ya estén guardadas en el
almacén del equipo; Windows las va descargando cuando un navegador las necesita,
de modo que un servidor con una raíz «nueva» para ese equipo falla con
CERTIFICATE_VERIFY_FAILED aunque el navegador lo abra sin problemas.
``truststore`` delega la verificación en Windows (que sí descarga la raíz); si
no está disponible se añaden las raíces de ``certifi`` a las del sistema.
"""

from __future__ import annotations

import logging
import ssl
import urllib.request

log = logging.getLogger(__name__)
_context: ssl.SSLContext | None = None


def ssl_context() -> ssl.SSLContext:
    global _context
    if _context is not None:
        return _context
    ctx: ssl.SSLContext | None = None
    try:
        import truststore

        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception as exc:  # noqa: BLE001 - sin truststore: almacén del sistema + certifi
        log.info("truststore no disponible (%s); se usa el almacén del sistema", type(exc).__name__)
        ctx = ssl.create_default_context()
        try:
            import certifi

            ctx.load_verify_locations(certifi.where())
        except Exception:  # noqa: BLE001
            pass
    _context = ctx
    return ctx


def urlopen(req, timeout: float = 60):
    """``urllib.request.urlopen`` con la verificación de certificados del sistema."""
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


def https_handler() -> urllib.request.HTTPSHandler:
    return urllib.request.HTTPSHandler(context=ssl_context())


__all__ = ["ssl_context", "urlopen", "https_handler"]
