"""Frozen evaluation suites + champion/challenger harness (§12).

Eval cases are DATA committed under evals/suites/frozen/ - the candidate
system can never edit its own exam (the promotion gate pins the suite hash).
Splits: held_out (must improve), regression (must not break),
irrelevant (skill must not hurt unrelated tasks - the anti-overfit floor).

Each case runs twice per arm where the checker allows: a disagreement between
two grading passes is recorded as UNCERTAIN and uncertainty rejects promotion.
"""

from __future__ import annotations

import hashlib
import json
import uuid as _uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sia.agents.base import BaseAgent
from sia.sandbox.local import LocalSandbox
from sia.tools import ToolExecutor


class EvalCaseError(RuntimeError):
    pass


@dataclass
class EvalCase:
    case_id: str
    split: str                 # held_out | regression | irrelevant
    role: str = "coder"
    task: str = ""
    setup_files: dict[str, str] = field(default_factory=dict)
    check_commands: list[str] = field(
        default_factory=lambda: ["python -m compileall -q ."])

    @staticmethod
    def from_dict(d: dict) -> EvalCase:
        return EvalCase(**d)


def load_suite(path: Path) -> tuple[list[EvalCase], str]:
    """Load a frozen suite; returns (cases, sha256 of the file)."""
    raw = Path(path).read_text(encoding="utf-8-sig")
    digest = hashlib.sha256(raw.encode()).hexdigest()
    data = json.loads(raw)
    cases = [EvalCase.from_dict(c) for c in data.get("cases", [])]
    if not cases:
        raise EvalCaseError(f"suite {path} has no cases")
    return cases, digest


BASELINE_SYSTEM = (
    "You are an expert Python engineer working in a sandbox workspace. "
    "Complete the task with your tools step by step, verify by executing, "
    "then set done=true."
)


def skill_system(champion_text: str | None, challenger_text: str | None) -> str:
    """Arm system prompt: baseline + optionally the playbooks under test."""
    parts = [BASELINE_SYSTEM]
    if champion_text:
        parts.append(f"### Team playbook (current practice):\n{champion_text}")
    if challenger_text:
        parts.append(f"### New playbook under evaluation:\n{challenger_text}")
    return "\n\n".join(parts)


@dataclass
class CaseResult:
    case_id: str
    split: str
    passed: bool
    steps: int
    duration_s: float
    uncertain: bool = False
    error: str = ""


async def _run_case(case: EvalCase, tmp_root: Path, llm: Any,
                    system_prompt: str) -> CaseResult:
    import time

    ws = tmp_root / f"case-{_uuid.uuid4().hex[:8]}"
    ws.mkdir(parents=True, exist_ok=True)
    for name, content in case.setup_files.items():
        target = ws / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    # The harness uses the real LocalSandbox-backed executor so checks run in
    # the same workspace the worker wrote to.
    sandbox = LocalSandbox(workspace_dir=ws)
    await sandbox.setup()
    tools = ToolExecutor(sandbox)

    agent = BaseAgent(llm, tools, max_steps=10)
    started = time.monotonic()
    error = ""
    try:
        await agent.run_task(
            system_prompt,
            f"Task: {case.task}\nWorkspace files: {sorted(case.setup_files) or 'none yet'}.",
            llm_role=case.role or "coder",
        )
    except Exception as err:  # noqa: BLE001 - failures are graded evidence
        error = f"{type(err).__name__}: {err}"
    steps = getattr(agent, "last_steps", 0) or 0

    # Grade twice; disagreement => uncertain (uncertainty rejects promotion).
    outcomes: list[bool] = []
    last_checker_output = ""
    for _ in range(2):
        ok = True
        for cmd in case.check_commands:
            res = await sandbox.exec(cmd)
            last_checker_output = f"{cmd} -> exit {res.exit_code}\n{res.stdout or ''}{res.stderr or ''}"
            if res.exit_code != 0:
                ok = False
                break
        outcomes.append(ok)

    await sandbox.teardown()
    error_tail = error
    if outcomes[0] is False and last_checker_output:
        error_tail = (error_tail + "\n" + last_checker_output)[-400:]
    return CaseResult(
        case_id=case.case_id, split=case.split, passed=outcomes[0],
        steps=steps, duration_s=round(time.monotonic() - started, 2),
        uncertain=len(set(outcomes)) > 1, error=error_tail,
    )


async def run_arm(cases: list[EvalCase], *, llm: Any, system_prompt: str,
                  work_root: Path, label: str) -> list[CaseResult]:
    work_root.mkdir(parents=True, exist_ok=True)
    out: list[CaseResult] = []
    for case in sorted(cases, key=lambda c: c.case_id):
        out.append(await _run_case(case, work_root / label, llm, system_prompt))
    return out


def summarize(results: list[CaseResult]) -> dict[str, Any]:
    by_split: dict[str, list[CaseResult]] = {}
    for r in results:
        by_split.setdefault(r.split, []).append(r)
    summary: dict[str, Any] = {"total": len(results), "splits": {}}
    for split, rs in by_split.items():
        summary["splits"][split] = {
            "cases": len(rs),
            "passed": sum(1 for r in rs if r.passed),
            "uncertain": sum(1 for r in rs if r.uncertain),
            "avg_steps": round(sum(r.steps for r in rs) / max(1, len(rs)), 2),
        }
    return summary
