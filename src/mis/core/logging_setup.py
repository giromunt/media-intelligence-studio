from __future__ import annotations

import logging
import logging.handlers
import re

from mis.core import paths

_SECRET = re.compile(r"(?i)(token|api[_-]?key|authorization|cookie|password)(\s*[=:]\s*)([^\s&\"']+)")


class RedactingFilter(logging.Filter):
    """Evita que tokens o cookies acaben en los registros."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        redacted = _SECRET.sub(r"\1\2***", msg)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if any(getattr(h, "_mis", False) for h in root.handlers):
        return
    root.setLevel(logging.DEBUG)
    fh = logging.handlers.RotatingFileHandler(
        paths.logs_dir() / "app.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    fh.addFilter(RedactingFilter())
    fh._mis = True  # type: ignore[attr-defined]
    root.addHandler(fh)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
