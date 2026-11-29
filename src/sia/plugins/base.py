"""Domain-plugin contract (PHASE_2_PLAN.md §11).

A plugin is the unit that extends SIA beyond software work. The contract a
plugin must satisfy - schemas, capabilities, tools, evaluators, risk classes,
human gates - is expressed as data plus handler factories so the runtime and
auditors can inspect it without executing anything.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

RiskClass = str  # "read" | "mutate" | "consequential"


@dataclass
class ToolDescriptor:
    name: str
    spec: str
    risk: RiskClass = "read"
    # Consequential tools additionally require a signed human approval whose
    # payload carries the artifact digest they act on.
    requires_human_approval: bool = False


@dataclass
class PluginContract:
    name: str
    persona_bases: set[str]
    capabilities: dict[str, dict[str, Any]]
    tools: list[ToolDescriptor]
    # Builds per-work-order handlers; receives an opaque context object the
    # plugin owns (e.g. ticket id + world).
    build_handlers: Callable[[dict], dict[str, Callable[[dict], Any]]]
    # Deterministic protected checks (evaluators) the org cannot weaken.
    evaluators: dict[str, Callable[[], int]] = field(default_factory=dict)
    version: str = "1"

    def tool_map(self) -> dict[str, ToolDescriptor]:
        return {t.name: t for t in self.tools}

    def describe(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "persona_bases": sorted(self.persona_bases),
            "capabilities": self.capabilities,
            "tools": [
                {"name": t.name, "risk": t.risk,
                 "requires_human_approval": t.requires_human_approval}
                for t in self.tools
            ],
        }


PLUGINS: dict[str, PluginContract] = {}


def register_plugin(contract: PluginContract) -> None:
    PLUGINS[contract.name] = contract
