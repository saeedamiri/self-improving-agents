from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ProviderConfig(BaseModel):
    # `openai_compatible`: any /v1/chat/completions endpoint (OpenAI, Ollama,
    # Zen, DeepSeek...). `claude_cli`: the local Claude Code CLI in print mode,
    # billed to whatever account it is logged into - see sia/llm/claude_cli.py.
    kind: Literal["openai_compatible", "claude_cli"] = "openai_compatible"
    base_url: str = ""
    api_key_env: str | None = None
    # claude_cli only: the executable, or an argv prefix (tests use
    # [python, fake_claude.py]). Resolved on PATH when it is a bare name.
    command: str | list[str] = "claude"


class RoleModel(BaseModel):
    provider: str = "zen"
    model: str = "big-pickle"
    # Ordered fallback chain (Stage 1 WS3 model routes). Primary is `model`.
    route: list[str] = Field(default_factory=list)


class SandboxConfig(BaseModel):
    mode: Literal["docker", "local"] = "docker"
    image: str = "python:3.12-slim"
    timeout_seconds: int = 120


class IngestConfig(BaseModel):
    """WP-20: which directories may be ingested as a repository.

    `_ingest_repository` used to validate only that the path `is_dir()`. With
    `GET /api/runs/{id}/files` and `/file`, that composed into arbitrary file
    read for anyone holding the access token: name a directory, have the server
    copy it into a workspace, then read it back over HTTP. The traversal guard
    on `/file` is correct but irrelevant, because ingestion brings the files
    inside the workspace first.

    Deny by default. `allowed_roots` is empty here and populated from
    `config/settings.yaml`; an empty list means *nothing* may be ingested, which
    is the safe failure. `settings.yaml` ships with the repository's own parent
    directory so the common case (working on projects next to this one) works
    without configuration, and anything else is a deliberate opt-in.
    """

    allowed_roots: list[Path] = Field(default_factory=list)


class LimitsConfig(BaseModel):
    max_fix_iterations: int = 3
    llm_max_retries: int = 2
    max_improvement_rounds: int = 2
    llm_timeout_seconds: int = 240
    watchdog_stale_seconds: int = 600
    # Model-route fallback budget: how many DISTINCT models may be tried per call.
    llm_fallback_budget: int = 1
    route_max_total_seconds: int = 900
    # Stage 4 graph-driven execution bounds for the generic DAG scheduler.
    max_parallel_subtasks: int = 2
    subtask_timeout_seconds: int = 3600


class DeployConfig(BaseModel):
    """Deployment pipeline. Runs only AFTER a human approves a run."""

    mode: Literal["off", "dry_run", "local_copy"] = "dry_run"
    # local_copy: also copy the packaged artifact here (directory must exist)
    target_dir: str | None = None


class RetentionConfig(BaseModel):
    """Stage 2 RetentionPolicy (filesystem layer; DB rows are small and kept)."""

    enabled: bool = False
    keep_days: int = 14
    # When True, delete events.jsonl too - otherwise only heavy subdirs
    # (workspace/, artifacts/, review/, base/, patches) are pruned.
    purge_events: bool = False


class Settings(BaseModel):
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    roles: dict[str, RoleModel] = Field(default_factory=lambda: {"default": RoleModel()})
    sandbox: SandboxConfig = SandboxConfig()
    limits: LimitsConfig = LimitsConfig()
    deploy: DeployConfig = DeployConfig()
    retention: RetentionConfig = RetentionConfig()
    ingest: IngestConfig = IngestConfig()
    run_root: Path = Path("runs")
    db_dsn: str | None = None
    skills_dir: Path = Path("skills")
    learning_enabled: bool = True

    def role(self, name: str) -> RoleModel:
        return self.roles.get(name) or self.roles["default"]

    def effective_db_dsn(self) -> str:
        """YAML override > SIA_DATABASE_URL env var > local docker-compose default."""
        return (
            self.db_dsn
            or os.environ.get("SIA_DATABASE_URL")
            or "postgresql://sia:sia@localhost:5434/sia"
        )

    def resolve_api_key(self, provider_name: str) -> str | None:
        provider = self.providers.get(provider_name)
        if provider is None:
            raise KeyError(f"Unknown provider '{provider_name}' (check config settings.yaml)")
        if provider.api_key_env:
            return os.environ.get(provider.api_key_env)
        return None


def _interpolate(node: Any) -> Any:
    """Recursively expand ${ENV_VAR} references in string values."""
    if isinstance(node, dict):
        return {key: _interpolate(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_interpolate(item) for item in node]
    if isinstance(node, str):

        def substitute(match: re.Match[str]) -> str:
            var = match.group(1)
            value = os.environ.get(var)
            if value is None:
                raise ValueError(
                    f"Environment variable '{var}' referenced in config is not set "
                    f"(add it to .env or export it)"
                )
            return value

        return _ENV_PATTERN.sub(substitute, node)
    return node


def _reject_paid_autoswitch(data: dict) -> dict:
    """WP-19: no environment variable may silently select a paid model.

    `settings.yaml` used to carry a `fast_roles` block (WP-03) that switched
    Planner and Verifier to a paid model the moment a named env var appeared -
    for any reason, including a key added for something unrelated. The operator
    got no signal and no choice.

    That mechanism is gone. Provider and model selection is now explicit: the
    static `roles:` map, or an operator's deliberate choice through
    /api/settings/roles (see core/runtime_settings.py). A leftover block in a
    hand-written config is refused loudly rather than ignored quietly, because
    silently dropping it would leave the operator believing routing they
    configured is still in force.
    """
    if "fast_roles" in data:
        raise ValueError(
            "config/settings.yaml contains a 'fast_roles' block. That mechanism "
            "was removed in WP-19 because it let an environment variable select "
            "a paid model with no operator signal. Remove the block and set the "
            "role explicitly under 'roles:', or from the Settings dialog."
        )
    return data


def _anchor_ingest_roots(data: dict, cfg_path: Path) -> dict:
    """Resolve relative ingest roots against the repo, not the process CWD.

    WP-20. A relative root like ".." would otherwise mean "the parent of
    wherever the server happened to be started" - so launching from a drive
    root would quietly permit the entire drive. For a control whose absence is an
    arbitrary-read primitive, that is not an acceptable failure mode.

    Anchored to the parent of the directory holding settings.yaml (i.e. the
    repository root), so the meaning is the same however the server is started.
    Absolute roots are left exactly as written.
    """
    ingest = data.get("ingest")
    if not isinstance(ingest, dict):
        return data
    roots = ingest.get("allowed_roots")
    if not roots:
        return data
    anchor = Path(cfg_path).resolve().parent.parent
    ingest["allowed_roots"] = [
        str(p) if Path(p).expanduser().is_absolute() else str(anchor / p)
        for p in roots
    ]
    return data


def load_settings(
    path: Path | str | None = None,
    *,
    env_file: Path | str | None = ".env",
) -> Settings:
    if env_file is not None:
        load_dotenv(env_file)
    cfg_path = Path(path) if path else Path("config/settings.yaml")
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    data = _interpolate(raw)
    data = _reject_paid_autoswitch(data)
    data = _anchor_ingest_roots(data, cfg_path)
    # Deployment override (DEPLOYMENT_READINESS_PLAN §3.1): containers have no
    # Docker daemon, so hosted deployments must resolve the sandbox to local.
    # Invalid values fail loudly in SandboxConfig's Literal validation.
    sandbox_mode = os.environ.get("SIA_SANDBOX_MODE", "").strip().lower()
    if sandbox_mode:
        data.setdefault("sandbox", {})["mode"] = sandbox_mode
    return Settings.model_validate(data)
