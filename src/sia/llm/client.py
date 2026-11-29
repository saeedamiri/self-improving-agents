"""OpenAI-compatible multi-provider LLM client.

One client implementation covers OpenAI, Ollama and OpenCode Zen: all expose the
/v1/chat/completions protocol. A `claude_cli` provider (sia/llm/claude_cli.py)
presents the same surface over the local Claude Code CLI, so it is routed,
retried and traced identically. Provider/endpoint/key resolution comes from Settings;
per-role model assignment via roles map. Includes:
- retry with exponential backoff on transient errors
- structured output helper returning validated pydantic models
- token usage + latency tracking per call
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)
from pydantic import BaseModel, Field, ValidationError

from sia.config import Settings
from sia.llm.claude_cli import ClaudeCliClient, ClaudeCliError
from sia.schemas import ChatMessage, LLMResponse, Usage

T = TypeVar("T", bound=BaseModel)

_TRANSIENT = (APIConnectionError, APITimeoutError, RateLimitError, InternalServerError)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


class ErrorClass:
    """Provider failure taxonomy (Stage 1 / WS3). Values are stable strings."""

    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    PROVIDER_INTERNAL = "provider_internal"
    AUTHENTICATION = "authentication"
    INVALID_REQUEST = "invalid_request"
    CONTEXT_LIMIT = "context_limit"
    STRUCTURED_OUTPUT = "structured_output"
    UNKNOWN = "unknown"


_RETRYABLE_CLASSES = {
    ErrorClass.RATE_LIMIT,
    ErrorClass.TIMEOUT,
    ErrorClass.CONNECTION,
    ErrorClass.PROVIDER_INTERNAL,
}


def classify_provider_error(err: Exception) -> tuple[str, int | None]:
    """Classify a provider exception into (error_class, retry_after_seconds).

    retry_after_seconds is parsed from the provider Retry-After header when the
    SDK exposes it on err.response; otherwise None.
    """
    # Hard wall-clock deadline from asyncio.wait_for maps onto TIMEOUT so
    # breaker/retry/fallback semantics apply identically to SDK timeouts.
    if isinstance(err, asyncio.TimeoutError):
        return ErrorClass.TIMEOUT, None
    if isinstance(err, ClaudeCliError):
        return err.error_class, None
    retry_after: int | None = None
    response = getattr(err, "response", None)
    if response is not None:
        headers = getattr(response, "headers", None) or {}
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw is not None:
            try:
                retry_after = int(float(raw))
            except (TypeError, ValueError):
                retry_after = None

    if isinstance(err, RateLimitError):
        return ErrorClass.RATE_LIMIT, retry_after
    if isinstance(err, APITimeoutError):
        return ErrorClass.TIMEOUT, None
    if isinstance(err, APIConnectionError):
        return ErrorClass.CONNECTION, None
    if isinstance(err, InternalServerError):
        return ErrorClass.PROVIDER_INTERNAL, None
    if isinstance(err, AuthenticationError):
        return ErrorClass.AUTHENTICATION, retry_after
    if isinstance(err, BadRequestError):
        message = str(err).lower()
        if "context length" in message or "maximum context" in message or "too many tokens" in message:
            return ErrorClass.CONTEXT_LIMIT, retry_after
        return ErrorClass.INVALID_REQUEST, retry_after
    return ErrorClass.UNKNOWN, retry_after


class ModelRoute(BaseModel):
    """Vendor-neutral per-role model route (Stage 1 / WS3).

    ``models`` is the ordered eligible chain: primary first, then fallbacks.
    Budgets bound how much may be spent trying before giving up.
    """

    role: str = "default"
    models: list[str]
    capability_requirements: list[str] = Field(default_factory=list)
    request_deadline_seconds: float = 240.0
    retry_budget: int = 2
    fallback_budget: int = 1
    max_total_elapsed_seconds: float = 900.0

    def eligible_chain(self) -> list[str]:
        seen: set[str] = set()
        chain: list[str] = []
        for m in self.models:
            if m and m not in seen:
                seen.add(m)
                chain.append(m)
        return chain


class LLMError(RuntimeError):
    """Raised when a provider call ultimately fails (after taxonomy/routing)."""


class StructuredOutputError(LLMError):
    pass


class LLMClient:
    def __init__(self, settings: Settings, breaker: Any | None = None) -> None:
        self.settings = settings
        self.breaker = breaker  # optional durable circuit breaker (Stage 2)
        self._clients: dict[str, AsyncOpenAI | ClaudeCliClient] = {}
        # WP-05: cache is keyed on the resolved (base_url, api_key) too, so a
        # runtime key/base_url change is picked up on the NEXT call, not
        # frozen for the process lifetime.
        self._client_keys: dict[str, tuple[str, str]] = {}
        self.total_usage = Usage()
        # Optional async callable receiving structured trace dicts (Stage 1 / WS3).
        self.trace_hook: Callable[[str, Any], Awaitable[None]] | None = None

    async def _trace(self, event_type: str, **fields: Any) -> None:
        if self.trace_hook is None:
            return
        try:
            await self.trace_hook(event_type, **fields)
        except Exception as err:  # noqa: BLE001 - tracing must never break calls
            print(f"[llm-trace] hook failed: {err}")

    def _runtime_settings_store(self):
        """WP-05 operator-configured providers/roles, lazily loaded and
        cached on the instance (same pattern as _active_tuned_route below)."""
        store = getattr(self, "_runtime_store", None)
        if store is None:
            try:
                from sia.core.runtime_settings import RuntimeSettingsStore

                store = RuntimeSettingsStore()
            except Exception as err:  # noqa: BLE001 - overlay must never break calls
                print(f"[llm] runtime-settings overlay unavailable: {err}")
                return None
            self._runtime_store = store
        return store

    def _effective_provider(self, provider_name: str) -> tuple[str, str]:
        """Resolve (base_url, api_key): runtime override > YAML > env var >
        none (WP-05). Raises LLMError only if the provider is unknown
        everywhere - a runtime override naming a brand-new provider (not in
        YAML at all) is valid, matching the "one form fits all
        OpenAI-compatible providers" design (DEPLOYMENT_READINESS_PLAN §7)."""
        store = self._runtime_settings_store()
        override = store.get_provider(provider_name) if store else None
        if override is not None:
            base_url = override.get("base_url") or ""
            api_key = override.get("api_key") or "EMPTY"
            if base_url:
                return base_url, api_key
            # override supplies only a key for an otherwise YAML-known provider
            provider = self.settings.providers.get(provider_name)
            if provider is not None:
                return provider.base_url, api_key
        provider = self.settings.providers.get(provider_name)
        if provider is None:
            raise LLMError(f"Unknown provider '{provider_name}'")
        return provider.base_url, (self.settings.resolve_api_key(provider_name) or "EMPTY")

    def _client_for(self, provider_name: str) -> AsyncOpenAI | ClaudeCliClient:
        base_url, api_key = self._effective_provider(provider_name)
        key = (base_url, api_key)
        if self._client_keys.get(provider_name) != key:
            provider = self.settings.providers.get(provider_name)
            if provider is not None and provider.kind == "claude_cli":
                # Deliberately ignores api_key: a Claude token is never read
                # from env or a settings file - it arrives with a run.
                self._clients[provider_name] = ClaudeCliClient(provider.command)
            else:
                self._clients[provider_name] = AsyncOpenAI(base_url=base_url, api_key=api_key)
            self._client_keys[provider_name] = key
        return self._clients[provider_name]

    def _runtime_role_override(self, role: str) -> dict | None:
        """WP-05: an operator-set role->provider/model override. Checked
        before the Stage 8 tuned-route overlay - an explicit runtime
        operator choice (e.g. "use my own key for this role") wins over an
        automated governance promotion."""
        store = self._runtime_settings_store()
        if store is None:
            return None
        entry = store.get_role(role)
        if isinstance(entry, dict) and entry.get("provider") and entry.get("model"):
            return {"provider": str(entry["provider"]), "model": str(entry["model"])}
        return None

    def _active_tuned_route(self, role: str) -> dict | None:
        """Approved tuned-model policy for a role, or None (Stage 8).

        The promotion pipeline records the canaried route in
        ActivePolicyStore (config/models/active.json). Serving consults it
        here so an approved model change actually reaches production runs -
        otherwise promotion would be bookkeeping only. Read per call: a
        promotion or rollback applies to the next request without a restart.
        """
        store = getattr(self, "_active_store", None)
        if store is None:
            try:
                from sia.core.tuning.registries import ActivePolicyStore

                store = ActivePolicyStore()
            except Exception as err:  # noqa: BLE001 - overlay must never break calls
                print(f"[llm] active-policy overlay unavailable: {err}")
                return None
            self._active_store = store
        try:
            entry = store.get(role)
        except Exception as err:  # noqa: BLE001 - corrupt file degrades to settings
            print(f"[llm] active-policy read failed for '{role}': {err}")
            return None
        route = (entry or {}).get("active_route") if isinstance(entry, dict) else None
        if isinstance(route, dict) and route.get("provider") and route.get("model"):
            # Unknown providers fail closed at _client_for; only overlays the
            # primary hop, so configured fallbacks stay reachable.
            if route["provider"] not in self.settings.providers:
                return None
            return {"provider": str(route["provider"]), "model": str(route["model"])}
        return None

    def _primary_provider(self, role: str) -> str:
        """Provider actually serving this role: an operator's runtime
        override (WP-05) first, then the approved tuned route when one is
        active, else the static settings assignment."""
        runtime = self._runtime_role_override(role)
        if runtime is not None:
            return runtime["provider"]
        overlay = self._active_tuned_route(role)
        if overlay is not None:
            return overlay["provider"]
        return self.settings.role(role).provider

    def provider_kinds_in_use(self) -> set[str]:
        """Kinds of the providers every known role currently routes to.

        Lets the server ask for a Claude login *before* a run starts rather
        than letting its first model call fail.
        """
        roles = set(self.settings.roles)
        store = self._runtime_settings_store()
        if store is not None:
            try:
                roles |= set(store.list_roles())
            except Exception:  # noqa: BLE001 - overlay must never break callers
                pass
        kinds: set[str] = set()
        for role in roles:
            provider = self.settings.providers.get(self._primary_provider(role))
            kinds.add(provider.kind if provider is not None else "openai_compatible")
        return kinds

    def _route_for(self, role: str) -> ModelRoute:
        """Build the ordered model route for a role.

        Precedence for the primary model: an operator's runtime override
        (WP-05) first, then an active tuned-model policy (PHASE_2_PLAN §13:
        model changes are operationally equivalent to other policy changes),
        else the static settings assignment. Fallback models still come from
        the configured role route, bounded by limits.llm_fallback_budget.
        """
        role_cfg = self.settings.role(role)
        limits = self.settings.limits
        runtime = self._runtime_role_override(role)
        overlay = self._active_tuned_route(role)
        if runtime is not None:
            primary_model = runtime["model"]
        elif overlay is not None:
            primary_model = overlay["model"]
        else:
            primary_model = role_cfg.model
        chain = [primary_model] + [
            m for m in getattr(role_cfg, "route", []) if m != primary_model
        ]
        chain = chain[: 1 + max(0, limits.llm_fallback_budget)]
        return ModelRoute(
            role=role,
            models=chain,
            request_deadline_seconds=float(limits.llm_timeout_seconds),
            retry_budget=max(1, limits.llm_max_retries),
            fallback_budget=limits.llm_fallback_budget,
            max_total_elapsed_seconds=float(limits.route_max_total_seconds),
        )

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        role: str = "default",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        route = self._route_for(role)
        provider_name = self._primary_provider(role)
        client = self._client_for(provider_name)
        retries = route.retry_budget
        normalized: list[ChatMessage] = []
        for m in messages:
            if isinstance(m, ChatMessage):
                normalized.append(m)
            elif isinstance(m, dict):
                # Domain plugins/compilers may pass plain {"role", "content"}
                # dicts; the wire format is identical after normalization.
                normalized.append(ChatMessage(role=str(m.get("role", "user")),
                                              content=str(m.get("content", ""))))
            else:
                raise TypeError(f"unsupported message type: {type(m).__name__}")
        payload = [m.model_dump(exclude_none=True) for m in normalized]
        total_started = time.monotonic()

        if self.breaker is not None:
            await self.breaker.before_call(provider_name)

        last_err: Exception | None = None
        last_class: str = ErrorClass.UNKNOWN
        models_tried = 0

        for model_name in route.eligible_chain():
            models_tried += 1
            elapsed = time.monotonic() - total_started
            if models_tried > 1 and elapsed > route.max_total_elapsed_seconds:
                break  # total elapsed budget exhausted - no further fallbacks

            for attempt in range(retries + 1):
                started = time.monotonic()
                # In-flight observability: emit BEFORE contacting the provider so a
                # hung/silent call is visible in the trace with its deadline, instead
                # of leaving an unexplained void between events.
                await self._trace(
                    "llm.attempt_started",
                    role=role,
                    provider=provider_name,
                    model=model_name,
                    fallback=models_tried > 1,
                    attempt=attempt + 1,
                    messages_count=len(payload),
                    deadline_seconds=self.settings.limits.llm_timeout_seconds,
                )
                try:
                    # Hard wall-clock enforcement: the SDK's per-request timeout
                    # alone proved insufficient against hangs below the HTTP
                    # layer (pool/proxy/socket states), leaving zombie runs.
                    # asyncio.wait_for guarantees this attempt always returns.
                    resp = await asyncio.wait_for(
                        client.chat.completions.create(
                            model=model_name,
                            messages=payload,
                            temperature=temperature if temperature is not None else 0.3,
                            max_tokens=max_tokens,
                            timeout=self.settings.limits.llm_timeout_seconds,
                        ),
                        timeout=route.request_deadline_seconds,
                    )
                    latency_ms = int((time.monotonic() - started) * 1000)
                    choice = resp.choices[0]
                    usage = resp.usage
                    used = Usage(
                        prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                        completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
                        total_tokens=getattr(usage, "total_tokens", 0) or 0,
                    )
                    self.total_usage = Usage(
                        prompt_tokens=self.total_usage.prompt_tokens + used.prompt_tokens,
                        completion_tokens=self.total_usage.completion_tokens + used.completion_tokens,
                        total_tokens=self.total_usage.total_tokens + used.total_tokens,
                    )
                    await self._trace(
                        "llm.call",
                        role=role,
                        provider=provider_name,
                        model=model_name,
                        fallback=models_tried > 1,
                        attempt=attempt + 1,
                        latency_ms=latency_ms,
                        prompt_tokens=used.prompt_tokens,
                        completion_tokens=used.completion_tokens,
                        finish_reason=getattr(choice, "finish_reason", None),
                        messages=payload,
                    )
                    if self.breaker is not None:
                        try:
                            await self.breaker.record_success(provider_name)
                        except Exception:  # noqa: BLE001 - breaker bookkeeping must not break calls
                            pass
                    return LLMResponse(
                        content=choice.message.content or "",
                        provider=provider_name,
                        model=model_name,
                        usage=used,
                        latency_ms=latency_ms,
                    )
                except Exception as err:
                    error_class, retry_after = classify_provider_error(err)
                    last_err = err
                    last_class = error_class

                    non_retryable = (
                        error_class == ErrorClass.AUTHENTICATION
                        or error_class == ErrorClass.INVALID_REQUEST
                        or error_class not in _RETRYABLE_CLASSES
                    )
                    await self._trace(
                        "llm.retry",
                        role=role,
                        provider=provider_name,
                        model=model_name,
                        fallback_candidate=models_tried < len(route.eligible_chain()),
                        error_class=error_class,
                        retry_after_seconds=retry_after,
                        non_retryable=non_retryable,
                        attempt=attempt + 1,
                        error=str(err)[:300],
                    )
                    if self.breaker is not None and error_class in _RETRYABLE_CLASSES:
                        try:
                            snap = await self.breaker.record_failure(provider_name)
                            if snap.get("state") == "open":
                                await self._trace(
                                    "llm.circuit_open",
                                    provider=provider_name,
                                    consecutive_failures=snap.get("consecutive_failures"),
                                    cooldown_until=str(snap.get("cooldown_until")),
                                )
                        except Exception:  # noqa: BLE001
                            pass

                    if non_retryable:
                        raise LLMError(
                            f"{error_class}: {err}"
                        ) from err

                    # Honor Retry-After when provided; else capped exponential backoff.
                    backoff = 2**attempt
                    delay = max(retry_after or 0, min(backoff, 30))
                    if attempt < retries:
                        await asyncio.sleep(delay)
                    continue

        raise LLMError(
            f"LLM call failed after trying {models_tried} model(s) "
            f"(last class {last_class}): {last_err}"
        ) from last_err

    async def complete_structured(
        self,
        schema: type[T],
        messages: list[ChatMessage],
        *,
        role: str = "default",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> T:
        """Ask for JSON conforming to `schema`, validate with pydantic, retry on parse failure."""
        instruction = (
            f"Respond with ONLY a single JSON object (no markdown fences, no commentary) "
            f"conforming exactly to this schema:\n{json.dumps(schema.model_json_schema())}"
        )
        convo = list(messages) + [ChatMessage(role="system", content=instruction)]
        correction = ""
        attempts = 2
        last_err: Exception | None = None
        for attempt in range(attempts):
            convo_with_fix = convo if not correction else convo + [
                ChatMessage(role="user", content=correction)
            ]
            response = await self.complete(
                convo_with_fix, role=role, temperature=temperature, max_tokens=max_tokens
            )
            try:
                parsed = schema.model_validate(_extract_json(response.content))
                await self._trace(
                    "llm.structured_ok",
                    role=role,
                    schema=schema.__name__,
                    attempt=attempt + 1,
                )
                return parsed
            except (ValueError, ValidationError) as err:
                last_err = err
                await self._trace(
                    "llm.parse_failure",
                    role=role,
                    schema=schema.__name__,
                    attempt=attempt + 1,
                    error_class=type(err).__name__,
                    error=str(err)[:300],
                    raw_response=response.content[:1000],
                )
                correction = (
                    f"Your previous reply was not valid JSON for the schema ({err}). "
                    f"Reply again with ONLY valid JSON."
                )
        raise StructuredOutputError(f"Failed to get valid {schema.__name__}: {last_err}")


def _extract_json(text: str) -> dict:
    cleaned = _THINK_RE.sub("", text.strip()).strip()
    cleaned = _FENCE_RE.sub("", cleaned).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found in response")
    # strict=False tolerates raw control characters inside strings (weak models do this)
    return json.loads(cleaned[start : end + 1], strict=False)
