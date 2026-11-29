"""Zwriter review tests — remaining Phase 2 exit-gate items (Stages 1 & 2).

Second review pass after builder claimed completion. Items below are required by
docs/PHASE_2_PLAN.md but were still absent at verification time:

  1. evidence contracts as schemas            (Stage 1 WS5, lines ~331-334)
  2. GoalSpec contract                        (Stage 2 deliverables, line ~425)
  3. documented PowerShell health/smoke path  (Stage 1 WS2, lines ~284-285)
  4. crash-injection / restart test classes   (Stage 2 Tests list, lines ~465-467)
  5. recorded force-stop -> restart -> resume demo (Stage 2 Exit gate, ~481-484)

Do not delete these tests to make the suite green — implement the behavior.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _missing(names: list[str]) -> list[str]:
    from sia import schemas

    return [n for n in names if not hasattr(schemas, n)]


def test_evidence_contracts_exist_in_schemas() -> None:
    """Spec WS5: Artifact, Attempt, EvaluationSpec, EvaluationResult, FailureBundle
    must exist as typed contracts, not only ad-hoc Postgres rows or dicts."""
    missing = _missing(
        ["Artifact", "Attempt", "EvaluationSpec", "EvaluationResult", "FailureBundle"]
    )
    assert not missing, (
        f"sia.schemas lacks evidence contracts {missing} (PHASE_2_PLAN.md §6 WS5)"
    )


def test_goal_spec_contract_exists() -> None:
    """Spec Stage 2 deliverable: 'Add GoalSpec, risk classification, assumptions,
    non-goals, clarification, evaluator-first planning, plan review, budget
    estimates.' Planning currently emits a bare TaskGraph."""
    missing = _missing(["GoalSpec"])
    assert not missing, (
        f"sia.schemas lacks {missing}: planner output has no normalized goal/risk/"
        "budget contract (PHASE_2_PLAN.md §7)"
    )


def test_windows_health_smoke_path_documented() -> None:
    """Spec WS2: 'Provide one documented PowerShell health/smoke path that
    distinguishes configuration, Docker-daemon, named-pipe, mount, image,
    database, and provider failures.'"""
    candidates = list((ROOT / "scripts").glob("*health*")) + list(
        (ROOT / "scripts").glob("*smoke*")
    )
    assert candidates, (
        "no PowerShell health/smoke script under scripts/ distinguishing "
        "config/docker-daemon/named-pipe/mount/image/db/provider failures "
        "(PHASE_2_PLAN.md §6 WS2)"
    )


def test_crash_injection_and_restart_test_classes_exist() -> None:
    """Spec Stage 2 Tests: 'Crash injection before and after every durable
    transition and side effect' plus 'Restart, lease expiry, idempotency,
    cancellation, and approval-during-restart tests.'"""
    pattern = re.compile(
        r"def test_\w*("
        r"crash_injection|inject_crash|after_restart|process_restart|"
        r"approval_during_restart|lease_expir|resume_after_restart)",
        re.IGNORECASE,
    )
    found: list[str] = []
    for p in (ROOT / "tests").glob("test_*.py"):
        if "zwriter" in p.name:  # reviewer probe files are not implementation tests
            continue
        found += [
            f"{p.name}: {line.strip()}"
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines()
            if pattern.search(line)
        ]
    assert found, (
        "no crash-injection / restart / approval-during-restart tests exist "
        "(PHASE_2_PLAN.md §7 Tests)"
    )


def test_stage2_restart_resume_demo_recorded() -> None:
    """Crash recovery / restart-resume without duplicating recorded side effects
    must remain documented in docs/ARCHITECTURE.md."""
    arch = (ROOT / "docs" / "ARCHITECTURE.md").read_text(
        encoding="utf-8", errors="ignore"
    )
    demo = re.search(
        r"(force-killed|process restart).{0,400}(never duplicates|without duplication)"
        r"|(never duplicates|without duplication).{0,400}(force-killed|process restart)",
        arch,
        re.IGNORECASE | re.DOTALL,
    )
    assert demo, (
        "docs/ARCHITECTURE.md must document crash-recovery restart-resume "
        "without duplicating recorded side effects"
    )
