"""Deterministic egress and action-scope enforcement (PHASE_2_PLAN.md §11).

Before any outbound connector call executes, the guard checks the destination
host, the HTTP method, the data classification of what is being sent, and a
per-minute rate budget. Everything is deny-by-default: a host or method not
explicitly in scope is rejected with a typed error before any I/O.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from urllib.parse import urlparse


class EgressDenied(PermissionError):
    pass


class RateLimited(RuntimeError):
    pass


@dataclass
class NetworkScope:
    allowed_hosts: list[str] = field(default_factory=list)
    allowed_methods: list[str] = field(default_factory=lambda: ["GET"])
    max_calls_per_minute: int = 30
    data_classes_allowed: list[str] = field(
        default_factory=lambda: ["public", "operational"]
    )

    def to_dict(self) -> dict:
        return {
            "allowed_hosts": list(self.allowed_hosts),
            "allowed_methods": list(self.allowed_methods),
            "max_calls_per_minute": self.max_calls_per_minute,
            "data_classes_allowed": list(self.data_classes_allowed),
        }


class EgressGuard:
    def __init__(self, scope: NetworkScope) -> None:
        self.scope = scope
        self._window_start = time.monotonic()
        self._calls_in_window = 0

    def _roll_window(self) -> None:
        if time.monotonic() - self._window_start >= 60.0:
            self._window_start = time.monotonic()
            self._calls_in_window = 0

    def check(self, url: str, method: str,
              data_class: str = "public") -> None:
        """Raise EgressDenied/RateLimited BEFORE any network I/O happens."""
        self._roll_window()
        host = (urlparse(url).hostname or "").lower()
        if not urlparse(url).scheme.startswith("http"):
            raise EgressDenied(f"non-http destination refused: {url[:80]}")
        if host not in [h.lower() for h in self.scope.allowed_hosts]:
            raise EgressDenied(
                f"egress denied: host '{host}' is not in the connector's "
                f"allowed hosts {self.scope.allowed_hosts}")
        method_u = method.upper()
        if method_u not in [m.upper() for m in self.scope.allowed_methods]:
            raise EgressDenied(
                f"egress denied: method {method_u} not allowed "
                f"(allowed: {self.scope.allowed_methods})")
        if data_class not in self.scope.data_classes_allowed:
            raise EgressDenied(
                f"egress denied: data class '{data_class}' outside scope "
                f"{self.scope.data_classes_allowed}")
        if self._calls_in_window >= self.scope.max_calls_per_minute:
            raise RateLimited(
                f"rate limit exceeded: {self._calls_in_window} calls in the "
                f"last minute (max {self.scope.max_calls_per_minute})")
        self._calls_in_window += 1
