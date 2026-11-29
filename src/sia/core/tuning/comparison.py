"""Champion/challenger comparison for fine-tuned role models (§13).

Both arms run the FROZEN suite with IDENTICAL prompts, tools, step budgets
and case order - the only difference is the model route serving the worker
role (base production route vs the tuned candidate's route). Uplift is then
a measured property, not an assertion.

Promotion (ModelPolicyGate):
- dataset lineage must verify (sha) and be decontaminated against the suite;
- challenger must show held-out parity-or-uplift with no out-of-domain
  regression; uncertainty rejects;
- promote applies the tuned route through ActivePolicyStore with instant
  fallback to the previous route.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sia.core.eval_suite import BASELINE_SYSTEM, run_arm, summarize
from sia.core.tuning.registries import ActivePolicyStore


@dataclass
class ComparisonOutcome:
    comparison: dict
    promoted: bool
    reasons: list[str]
    canary: str = ""
    rolled_back: bool = False


def _apply_route(settings: Any, role: str, route: dict):
    """Deep-copied settings whose `role` resolves to the given tuned route."""
    from copy import deepcopy

    s = deepcopy(settings)

    class _RoleModel:  # duck-typed RoleModel (provider/model/route attributes)
        def __init__(self, r: dict):
            self.provider = r.get("provider", "default")
            self.model = r.get("model", "default")
            self.route = list(r.get("route", []) or [])
            self.api_key_env = ""

        def __iter__(self):
            return iter([])

    s.roles[role] = _RoleModel(route)
    return s


class ModelTuningPipeline:
    def __init__(self, *, settings: Any, store: ActivePolicyStore,
                 work_root: Path,
                 llm_factory: Callable[[Any], Any]) -> None:
        """llm_factory(settings) -> LLMClient bound to those settings; each
        arm builds its own client so role-route overrides take effect."""
        self.settings = settings
        self.store = store
        self.work_root = Path(work_root)
        self.llm_factory = llm_factory

    def arm_system(self, role: str) -> str:
        return BASELINE_SYSTEM + f"\n(Serving role: {role})"

    async def compare(self, cand: Any, suite_path: Path) -> dict:
        from sia.core.eval_suite import EvalCase

        raw = Path(suite_path).read_text(encoding="utf-8-sig")
        suite_sha = hashlib.sha256(raw.encode()).hexdigest()
        cases = [EvalCase.from_dict(c)
                 for c in (json.loads(raw).get("cases") or [])]

        base_llm = self.llm_factory(self.settings)
        base_results = await run_arm(
            sorted(cases, key=lambda c: c.case_id), llm=base_llm,
            system_prompt=self.arm_system(cand.role),
            work_root=self.work_root / cand.name / "base", label="base")
        base_summary = summarize(base_results)

        cand_llm = None
        serving_error = ""
        try:
            cand_settings = _apply_route(self.settings, cand.role,
                                         cand.candidate_route)
            cand_llm = self.llm_factory(cand_settings)
            # Serving compatibility probe before spending the whole arm.
            await cand_llm.complete(
                [{"role": "user", "content": "ping"}],
                role=cand.role)
        except Exception as err:  # noqa: BLE001 - serving failures are evidence
            serving_error = f"{type(err).__name__}: {err}"

        if cand_llm is not None and not serving_error:
            chall_results = await run_arm(
                sorted(cases, key=lambda c: c.case_id), llm=cand_llm,
                system_prompt=self.arm_system(cand.role),
                work_root=self.work_root / cand.name / "candidate",
                label="candidate")
            chall_summary = summarize(chall_results)
        else:
            chall_summary = {"total": 0, "splits": {},
                             "serving_error": serving_error}

        return {
            "suite_sha256": suite_sha,
            "dataset_name": cand.dataset_name,
            "base_route": dict(cand.base_route),
            "candidate_route": dict(cand.candidate_route),
            "champion": base_summary,
            "challenger": chall_summary,
        }

    def gate(self, cand: Any, comparison: dict, *,
             dataset_sha_ok: bool, decontaminated: bool) -> tuple[bool, list[str]]:
        reasons: list[str] = []
        if not dataset_sha_ok:
            reasons.append("dataset sha mismatch: build is not reproducible")
        if not decontaminated:
            reasons.append("dataset not decontaminated against the frozen suite")
        chall = comparison.get("challenger", {})
        if chall.get("serving_error"):
            reasons.append(f"adapter serving failed: {chall['serving_error'][:200]}")
        splits = chall.get("splits", {})
        champ_splits = comparison.get("champion", {}).get("splits", {})
        held = splits.get("held_out", {})
        if held.get("uncertain", 0) > 0:
            reasons.append("uncertain grading on held-out split")
        champ_held = champ_splits.get("held_out", {}).get("passed", 0)
        if held and held.get("passed", 0) < champ_held:
            reasons.append(
                f"held-out regression: {held.get('passed')} < base {champ_held}")
        irrel = splits.get("irrelevant", {})
        champ_irrel = champ_splits.get("irrelevant", {}).get("passed", 0)
        if irrel and irrel.get("passed", 0) < champ_irrel:
            reasons.append(
                f"out-of-domain regression: {irrel.get('passed')} < base {champ_irrel}")
        if not held:
            reasons.append("no held-out results from the adapted model")
        return (not reasons), reasons

    async def promote_with_canary(
        self, *, role: str, candidate_name: str, tuned_route: dict,
        regression_cases: list[Any], suite_path: Path,
        approved_by: str | None = None,
        baseline_route: dict | None = None,
        emit: Callable[[str, dict], Awaitable[None]] | None = None,
    ) -> dict:
        """Apply the tuned route, re-run the regression split as the canary,
        and roll back to the fallback route on any failure.

        Model promotion is a policy change: it requires an explicit operator
        approval (`approved_by`) BEFORE application - an unapproved tuned
        route never serves traffic, mirroring the skill-promotion gate."""
        if not approved_by:
            return {"promoted": False, "canary": "not_run",
                    "reasons": [("promotion requires explicit operator "
                                 "approval (approved_by=...)")]}
        if not regression_cases:
            # A canary with zero cases proves nothing - refusing keeps the
            # promotion path honest even when callers forget the split.
            return {"promoted": False, "canary": "not_run",
                    "reasons": ["cannot canary on an empty regression split"]}
        # The instant-fallback route is the PREVIOUS active production route;
        # when this role has no tuned policy yet, the candidate's recorded
        # base_route (the production route it was branched from) restores.
        previous_entry = self.store.get(role)
        fallback_route = (previous_entry or {}).get("active_route") \
            if previous_entry else (baseline_route or None)
        if not fallback_route:
            base_role = getattr(self.settings, "role", lambda r: None)(role)
            fallback_route = {"provider": getattr(base_role, "provider", "zen"),
                              "model": getattr(base_role, "model", "default")}
        self.store.apply(role, tuned_route,
                         fallback_route=dict(fallback_route),
                         candidate_name=candidate_name)
        try:
            cand_settings = _apply_route(self.settings, role, tuned_route)
            llm = self.llm_factory(cand_settings)
            results = await run_arm(
                sorted(regression_cases, key=lambda c: c.case_id), llm=llm,
                system_prompt=self.arm_system(role),
                work_root=self.work_root / candidate_name / "canary",
                label="canary")
            summary = summarize(results)
            reg = summary["splits"].get("regression", {})
            if reg and reg.get("passed", 0) < reg.get("cases", 1):
                raise RuntimeError(
                    f"canary failed: regression {reg.get('passed')}/{reg.get('cases')}")
            if emit:
                await emit("model.canary_passed",
                           role=role, candidate=candidate_name)
            return {"promoted": True, "canary": "passed", **summary}
        except Exception as err:  # noqa: BLE001 - any canary failure rolls back
            self.store.rollback(role)
            if emit:
                await emit("model.canary_failed_rolled_back",
                           role=role, candidate=candidate_name,
                           error=str(err)[:300])
            return {"promoted": False, "canary": "failed",
                    "rolled_back": True, "error": str(err)[:300]}
