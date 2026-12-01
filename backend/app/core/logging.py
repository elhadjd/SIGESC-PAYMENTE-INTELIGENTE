"""Structured logging with redaction of sensitive financial data."""

from __future__ import annotations

import logging
import re
import sys
from typing import Any

# Patterns that must never appear fully in logs
_REDACT_PATTERNS = [
    (re.compile(r"\b\d{10,20}\b"), "[ACCOUNT_REDACTED]"),
    (re.compile(r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"zpi_[A-Za-z0-9_-]{20,}"), "zpi_[REDACTED]"),
]


class RedactingFilter(logging.Filter):
    """Strip account numbers and secrets from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: self._redact_value(v) for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(self._redact_value(a) for a in record.args)
        return True

    @classmethod
    def _redact_value(cls, value: object) -> object:
        if isinstance(value, str):
            return cls._redact(value)
        return value

    @staticmethod
    def _redact(text: str) -> str:
        for pattern, replacement in _REDACT_PATTERNS:
            text = pattern.sub(replacement, text)
        return text


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if root.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    )
    handler.addFilter(RedactingFilter())
    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def safe_log_extra(**kwargs: Any) -> dict[str, Any]:
    """Prepare extra fields with basic redaction."""
    return {k: RedactingFilter._redact(str(v)) for k, v in kwargs.items()}
