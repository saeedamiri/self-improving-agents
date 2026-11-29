"""Probe configured providers: list models and report reachability.

Used two ways, deliberately sharing one implementation so the CLI table and the
Settings dialog can never disagree about whether a provider is reachable:

- `python -m sia.llm.probe` prints a table;
- `GET /api/settings/providers/{name}/models` (WP-19) returns the same result
  as JSON, so an operator picks a model from what the endpoint actually offers
  instead of typing a string and finding out when a run fails.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from openai import AuthenticationError, NotFoundError

from sia.config import Settings, load_settings
from sia.llm.claude_cli import ClaudeCliClient, ClaudeCliError
from sia.llm.client import ErrorClass, LLMClient

#: Zen returns no pricing field on its model entries - only id, object, created,
#: owned_by and shutdown_date - so a `-free` suffix is the only free-tier signal
#: available. Treated as a hint, never rendered as a price or a guarantee.
FREE_SUFFIX = "-free"

#: Providers whose models are free by construction: they run on the operator's
#: own hardware and bill nobody.
LOCAL_PROVIDERS = frozenset({"ollama"})


def cost_hint(provider: str, model_id: str, kind: str = "openai_compatible") -> str:
    """'local' | 'free' | 'subscription' | 'unknown'. Never 'paid' - absence of
    evidence only. `subscription`: the Claude CLI bills the account it is
    logged into, which counts against a plan's usage limits, not per token."""
    if provider in LOCAL_PROVIDERS:
        return "local"
    if kind == "claude_cli":
        return "subscription"
    if model_id.endswith(FREE_SUFFIX):
        return "free"
    return "unknown"


@dataclass
class ProbeResult:
    provider: str
    status: str          # ok | auth-error | bad-endpoint | unreachable
    detail: str = ""
    models: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


async def probe_provider(settings: Settings, name: str) -> ProbeResult:
    """Reachability plus the model ids a provider actually offers.

    Not every OpenAI-compatible endpoint implements `models.list()`. A provider
    that refuses it is reported as `bad-endpoint` rather than broken, so callers
    can fall back to a free-text model field instead of blocking the operator.
    """
    try:
        client = LLMClient(settings)._client_for(name)
        page = await client.models.list()
        detail = ""
        if isinstance(client, ClaudeCliClient):
            # Outside any run, so this sees only the CLI's own login.
            detail = (
                "Claude CLI logged in"
                if await client.logged_in()
                else "no CLI login - each run asks for a Claude auth token"
            )
        return ProbeResult(name, "ok", detail, models=[m.id for m in page.data])
    except AuthenticationError:
        return ProbeResult(name, "auth-error", "API key missing or rejected")
    except ClaudeCliError as err:
        status = "auth-error" if err.error_class == ErrorClass.AUTHENTICATION else "unreachable"
        return ProbeResult(name, status, str(err)[:200])
    except NotFoundError as err:
        return ProbeResult(name, "bad-endpoint", str(err)[:200])
    except Exception as err:  # noqa: BLE001 - probe reports any failure as a row
        return ProbeResult(name, "unreachable", f"{type(err).__name__}: {err}"[:200])


async def run_probe() -> None:
    settings = load_settings()
    print(f"{'provider':<10} {'status':<12} details")
    print("-" * 90)
    for name in settings.providers:
        result = await probe_provider(settings, name)
        detail = result.detail
        if result.ok:
            shown = result.models[:5]
            detail = ", ".join(shown) + (" ..." if len(result.models) > 5 else "")
            kind = settings.providers[name].kind
            free = sum(1 for m in result.models if cost_hint(name, m, kind) in ("local", "free"))
            detail += f"   [{len(result.models)} models, {free} free/local]"
            if result.detail:
                detail += f"   {result.detail}"
        print(f"{name:<10} {result.status:<12} {detail}")


if __name__ == "__main__":
    asyncio.run(run_probe())
