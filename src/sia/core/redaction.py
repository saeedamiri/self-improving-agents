"""Secret redaction applied before anything is persisted or published.

Two layers:
1. Registered values - exact substrings that must never appear in output
   (API keys, tokens, DSNs collected from the environment at startup).
2. Structural patterns - common secret shapes even when unregistered
   (sk-... keys, Authorization headers, api_key=/token= assignments,
   provider connection strings).

Redaction happens on every string inside an event payload before it touches
disk, a WebSocket frame, or an error message.
"""

from __future__ import annotations

import os
import re
from typing import Any

_SECRET_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "DSN", "CREDENTIAL")

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    ("auth-header", re.compile(r"(?i)\bauthorization\s*:\s*(?:(?:bearer|basic|token)\s+)?\S+")),
    (
        "credential-assignment",
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?token|secret|password|passwd|pwd)"
            r'(\s*[=:]\s*|\s*"\s*:\s*")\s*["\']?[A-Za-z0-9_\-.+/]{8,}'
        ),
    ),
    (
        "connection-string",
        re.compile(
            r"\b(postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^\s:/@]+:[^\s/@]+@"
        ),
    ),
]

_MASK = "[REDACTED:{label}]"


def collect_env_secrets(environ: dict[str, str] | None = None) -> list[str]:
    """Return secret VALUES from the environment (never the names)."""
    env = environ if environ is not None else os.environ
    values: list[str] = []
    for name, value in env.items():
        if not value or len(value) < 8:
            continue
        if any(marker in name.upper() for marker in _SECRET_ENV_MARKERS):
            values.append(value)
    return values


_RUNTIME_SECRETS: list[str] = []


def register_runtime_secret(value: str) -> None:
    """Register a secret value process-wide so every default_redactor() masks it."""
    if value and len(value) >= 8 and value not in _RUNTIME_SECRETS:
        _RUNTIME_SECRETS.append(value)
        _RUNTIME_SECRETS.sort(key=len, reverse=True)


def clear_runtime_secrets() -> None:
    """Clear process-wide runtime secrets (primarily for test isolation)."""
    _RUNTIME_SECRETS.clear()


class Redactor:
    def __init__(
        self,
        registered_values: list[str] | None = None,
        *,
        include_global: bool = False,
    ) -> None:
        self._include_global = include_global
        self._values = [v for v in (registered_values or []) if len(v) >= 8]
        # Longest first so overlapping secrets are fully masked.
        self._values.sort(key=len, reverse=True)

    def register(self, value: str) -> None:
        if value and len(value) >= 8 and value not in self._values:
            self._values.append(value)
            self._values.sort(key=len, reverse=True)
        if self._include_global:
            register_runtime_secret(value)

    def redact_text(self, text: str) -> str:
        values = self._values
        if self._include_global and _RUNTIME_SECRETS:
            # Merge longest-first so newly registered runtime secrets are masked
            # even by Redactor instances created before registration.
            merged = list(dict.fromkeys([*self._values, *_RUNTIME_SECRETS]))
            merged.sort(key=len, reverse=True)
            values = merged
        for value in values:
            if value in text:
                text = text.replace(value, _MASK.format(label="env-secret"))
        for label, pattern in _PATTERNS:
            text = pattern.sub(lambda m, _label=label: _MASK.format(label=_label), text)
        return text

    def redact_obj(self, obj: Any) -> Any:
        """Deep-walk dicts/lists/tuples/strings; everything else passes through."""
        if isinstance(obj, str):
            return self.redact_text(obj)
        if isinstance(obj, dict):
            return {key: self.redact_obj(value) for key, value in obj.items()}
        if isinstance(obj, (list, tuple)):
            converted = [self.redact_obj(item) for item in obj]
            return type(obj)(converted) if isinstance(obj, tuple) else converted
        return obj


def default_redactor() -> Redactor:
    """Redactor preloaded with env secrets and synced with runtime-registered secrets."""
    return Redactor(registered_values=collect_env_secrets(), include_global=True)
