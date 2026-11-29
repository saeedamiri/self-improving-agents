"""Workflow registry: load/validate/save WorkflowSpecs as versioned YAML files.

Phase 2 Stage 4 API surface (PHASE_2_PLAN.md §16 item 4): workflow drafts,
graph validation, and graphical/chat round-trip all operate on the same
versioned data. Saved files live in config/workflows/ alongside the team
registry pattern; `approved` mirrors teams - only approved workflows may be
attached to runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from sia.schemas.workflow import WorkflowSpec

_WORKFLOWS_DIR = Path("config/workflows")


def workflows_dir() -> Path:
    _WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    return _WORKFLOWS_DIR


def _safe_name(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "-_").rstrip() or "workflow"


def workflow_file(name: str) -> Path:
    """Filesystem path for one saved workflow - the ONLY sanctioned way to
    turn an external name into a path (traversal-safe)."""
    return workflows_dir() / f"{_safe_name(name)}.yaml"


def save_workflow(name: str, spec: WorkflowSpec | dict[str, Any]) -> Path:
    """Persist a workflow spec under config/workflows/<safe>.yaml."""
    data = spec.model_dump(mode="json") if isinstance(spec, WorkflowSpec) else spec
    safe = _safe_name(name)
    path = workflows_dir() / f"{safe}.yaml"
    path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path


def load_workflow(name: str, *, allow_unapproved: bool = False) -> WorkflowSpec:
    """Load a saved workflow; unapproved ones stay out of real runs."""
    path = workflow_file(name)
    if not path.exists():
        raise KeyError(f"unknown workflow '{name}' (no {path})")
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    spec = WorkflowSpec.model_validate(data)
    spec.name = name
    if not allow_unapproved and not bool(data.get("approved", False)):
        raise ValueError(f"workflow '{name}' exists but is not approved for runs")
    return spec


def list_workflows() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(workflows_dir().glob("*.yaml")):
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
            spec = WorkflowSpec.model_validate(data)
            out.append({
                "name": p.stem,
                "workflow_id": spec.workflow_id,
                "title": spec.name or p.stem,
                "approved": bool(data.get("approved", False)),
                "nodes": [
                    {
                        "id": n.id,
                        "type": n.type,
                        "persona": n.persona,
                        "title": n.title or n.id,
                        "depends_on": list(n.depends_on),
                        "lane_id": n.lane_id,
                        "path_scope": list(n.path_scope) if n.path_scope else None,
                    }
                    for n in spec.nodes
                ],
            })
        except Exception as err:  # noqa: BLE001 - surface broken files in UI
            out.append({"name": p.stem, "error": str(err)[:200]})
    return out


def set_approved(name: str, approved: bool) -> bool:
    path = workflow_file(name)
    if not path.exists():
        return False
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    data["approved"] = approved
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return True


def validation_problems(data: dict[str, Any]) -> list[str]:
    """Validate raw spec data WITHOUT raising; returns the problem list."""
    try:
        spec = WorkflowSpec.model_validate(data)
    except Exception as err:  # noqa: BLE001 - validation errors are the product here
        message = str(err)
        # Pydantic wraps our ValueError messages; keep them readable either way.
        return [line.strip() for line in message.splitlines() if line.strip()][-5:]
    return spec.validate()


COMPILE_INSTRUCTION = (
    "Compile this plain-language description into a WorkflowSpec graph. Rules: "
    "node type is one of agent/integration/human_gate/fan_out/fan_in; agent "
    "personas in coder/tester/debugger/verifier/researcher; depends_on forms a "
    "DAG (no cycles, no unknown ids, no self-dependency); parallel agents that "
    "own separate territories get non-overlapping path_scope lists; give every "
    "node a short unique id and plain title; use human_gate only where a "
    "decision genuinely matters; at least one agent node is mandatory."
)


async def compile_workflow_draft(llm: Any, description: str) -> WorkflowSpec:
    """Plain-language description -> validated WorkflowSpec draft (LLM)."""
    return await llm.complete_structured(
        WorkflowSpec,
        [
            {"role": "system", "content": COMPILE_INSTRUCTION},
            {"role": "user", "content": description},
        ],
        role="planner",
        temperature=0.1,
    )
