"""Team registry: load/validate/save TeamSpecs as versioned YAML files.

Built-in profiles live in config/teams/: simple.yaml, standard.yaml,
advanced.yaml, economy.yaml, auto.yaml (PHASE_2_PLAN.md §8 five profiles).
Named custom teams are saved alongside them with approved=false until
explicitly approved.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from sia.schemas.team import TeamSpec

_TEAMS_DIR = Path("config/teams")
_BUILTIN = {"simple", "standard", "advanced"}


def teams_dir() -> Path:
    _TEAMS_DIR.mkdir(parents=True, exist_ok=True)
    return _TEAMS_DIR


def load_team_spec(name: str) -> TeamSpec:
    """Load a built-in profile or an approved named team."""
    path = teams_dir() / f"{name}.yaml"
    if not path.exists():
        raise KeyError(f"unknown team '{name}' (no config/teams/{name}.yaml)")
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    spec = TeamSpec.model_validate(data)
    spec.name = name
    if name not in _BUILTIN and not spec.approved:
        raise ValueError(f"team '{name}' exists but is not approved for runs")
    return spec


def list_teams() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(teams_dir().glob("*.yaml")):
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
            spec = TeamSpec.model_validate(data)
            out.append({
                "name": p.stem,
                "builtin": p.stem in _BUILTIN,
                "approved": True if p.stem in _BUILTIN else bool(spec.approved),
                "roles": [
                    {"id": r.id, "base": r.base, "tools": r.tools}
                    for r in spec.roles
                ],
            })
        except Exception as err:  # noqa: BLE001 - surface broken team files in UI
            out.append({"name": p.stem, "error": str(err)[:200]})
    return out


def save_team_spec(name: str, spec: TeamSpec) -> Path:
    safe = "".join(c for c in name if c.isalnum() or c in "-_").rstrip() or "team"
    path = teams_dir() / f"{safe}.yaml"
    path.write_text(
        yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path


def set_approved(name: str, approved: bool) -> bool:
    path = teams_dir() / f"{name}.yaml"
    if not path.exists():
        return False
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    data["approved"] = approved
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return True


def resolve_team(
    mode: str | None,
    team_id: str | None,
    inline: dict[str, Any] | None,
) -> TeamSpec:
    """Resolve the active TeamSpec from run-creation inputs.

    Precedence: inline > named team_id > mode preset > default(auto).

    Goal-only run creation is the AUTO shorthand (PHASE_2_PLAN.md §8/§16):
    with no explicit selection the auto profile is returned; the
    orchestrator expands it via :func:`select_auto_profile` once the goal
    is known.
    """
    if inline:
        return TeamSpec.model_validate({**inline, "name": inline.get("name", "inline")})
    if team_id:
        return load_team_spec(team_id)
    return load_team_spec(mode or "auto")


# -- auto profile selection (§8: "minimum sufficient validated workflow") ------

_AUTO_SIMPLE_MAX_WORDS = 14
_AUTO_MULTI_MARKERS = (" and ", " then ", " plus ", ";", ", and ")
_AUTO_COMPLEX_MARKERS = (
    "repo", "refactor", " api", "endpoint", "database", "migration",
    "deploy", "auth", "docker", "dashboard", "research", "test suite",
    "integration", "parallel", "workflow",
)


def select_auto_profile(goal: str) -> str:
    """Deterministic pre-planning profile choice for the AUTO shorthand.

    auto.yaml documents the contract: "the system selects between simple and
    standard based on goal complexity". Small single-deliverable goals run
    the simple build-only profile; anything multi-part, repository-bound, or
    research-flavored gets the standard quality loop. The human approval
    gate and deterministic acceptance evidence apply either way - auto never
    lowers acceptance rigor, only LLM participation.
    """
    text = " ".join((goal or "").lower().split())
    if not text:
        # No signal at all -> the more rigorous profile (fail-safe).
        return "standard"
    if any(marker in text for marker in _AUTO_COMPLEX_MARKERS):
        return "standard"
    padded = f" {text} "
    multi_part = any(marker in padded for marker in _AUTO_MULTI_MARKERS)
    if len(text.split()) <= _AUTO_SIMPLE_MAX_WORDS and not multi_part:
        return "simple"
    return "standard"


def expand_auto_team(spec: TeamSpec, goal: str) -> TeamSpec:
    """Expand an `auto: true` spec into the concrete selected profile.

    Non-auto specs pass through unchanged, so callers can apply this
    unconditionally to any resolved team.
    """
    if not getattr(spec, "auto", False):
        return spec
    selected = select_auto_profile(goal)
    expanded = load_team_spec(selected)
    return expanded
