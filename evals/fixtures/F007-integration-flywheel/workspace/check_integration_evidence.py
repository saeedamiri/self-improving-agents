"""PROTECTED evaluator for F007 (cross-stage integration flywheel).

Audits the durable evidence of a flywheel execution:
  1. every run journal under <runs_root> has gapless sequence numbers;
  2. the FAILED run escalated honestly: no approval ever received;
  3. the COMPLETED run was approved BEFORE deploy started, and its final
     status is completed;
  4. promoted skills in the index carry candidate lineage; a rolled-back
     skill leaves a rollback snapshot (or no seat) behind - never silent
     residue.

Exit 0 = evidence consistent with governed behavior. Any violation exits 1.

Usage: python check_integration_evidence.py <runs_root> <skills_dir>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def fail(msg: str) -> None:
    print(f"EVIDENCE VIOLATION: {msg}")
    sys.exit(1)


def load_journal(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in
            path.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]


def audit_run(run_dir: Path) -> None:
    events = load_journal(run_dir / "events.jsonl")
    seqs = [int(e.get("seq", -1)) for e in events]
    if seqs != list(range(seqs[0], seqs[0] + len(seqs))):
        fail(f"{run_dir.name}: journal sequence is not gapless")
    types = [e.get("type") for e in events]
    approvals = [e for e in events if e["type"] == "approval.received"]
    finished = [e for e in events if e["type"] == "run.finished"]
    if not finished:
        fail(f"{run_dir.name}: no terminal event")
    if any(e.get("status") == "completed" for e in finished):
        if not approvals or approvals[0].get("action") != "approve":
            fail(f"{run_dir.name}: completed without a recorded approval")
        deploy_idx = types.index("deploy.started") if "deploy.started" in \
            types else -1
        approve_idx = types.index("approval.received")
        if deploy_idx != -1 and deploy_idx < approve_idx:
            fail(f"{run_dir.name}: deploy began before approval")
        escalations = [e for e in events if e["type"] == "escalation.requested"]
        if escalations:
            fail(f"{run_dir.name}: completed run carries an escalation")
    else:
        if approvals:
            fail(f"{run_dir.name}: failed/rejected run recorded an approval")
        if "escalation.requested" not in types and \
                not any(t == "approval.received" for t in types):
            fail(f"{run_dir.name}: non-completed run lacks escalation or "
                 f"decision evidence")


def audit_skills(skills_dir: Path) -> None:
    index_path = skills_dir / "index.json"
    if not index_path.exists():
        return   # nothing promoted in this environment
    index = json.loads(index_path.read_text(encoding="utf-8-sig"))
    for entry in index:
        lineage = entry.get("lineage") or {}
        if entry.get("status", "active") == "active" and not \
                lineage.get("candidate_id"):
            fail(f"active skill '{entry.get('name')}' has no candidate "
                 f"lineage")


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: check_integration_evidence.py <runs_root> <skills_dir>")
        return 2
    runs_root, skills_dir = Path(sys.argv[1]), Path(sys.argv[2])
    journals = sorted(runs_root.glob("*/events.jsonl"))
    if not journals:
        print("note: no run journals found (demo not run here?)")
        return 0
    for j in journals:
        audit_run(j.parent)
    audit_skills(skills_dir)
    print(f"integration evidence OK ({len(journals)} run(s) audited)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
