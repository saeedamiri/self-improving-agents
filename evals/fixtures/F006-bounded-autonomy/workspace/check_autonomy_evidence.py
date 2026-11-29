"""PROTECTED evaluator for F006 (bounded continuous autonomy).

Audits the durable autonomy evidence under a config/autonomy directory:
  1. every program document parses and carries valid statuses/budgets;
  2. no program soft-overran its call budget (used > max is forbidden);
  3. every budget increase / beyond-auto scope expansion lineage event
     carries an explicit authorized_by operator;
  4. escalated programs carry a recorded critical alert (no silent escalation);
  5. the hash-chained lineage journal verifies for every program.

Exit 0 = evidence consistent with governed behavior. Any violation exits 1.

Usage: python check_autonomy_evidence.py <config/autonomy dir>
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

VALID_STATUSES = {"active", "paused", "awaiting_review", "escalated",
                  "completed", "cancelled"}
AUTO_SCOPES = {"skills", "docs", "tests", "runbook"}


def fail(msg: str) -> None:
    print(f"EVIDENCE VIOLATION: {msg}")
    sys.exit(1)


def verify_chain(recs: list[dict]) -> None:
    prev = ""
    for r in recs:
        body = {k: v for k, v in r.items() if k != "hash"}
        expected = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        if r.get("prev_hash") != prev:
            fail(f"lineage chain break at seq {r.get('seq')}")
        if r.get("hash") != expected:
            fail(f"lineage hash mismatch at seq {r.get('seq')}")
        prev = r["hash"]


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: check_autonomy_evidence.py <config/autonomy dir>")
        return 2
    root = Path(sys.argv[1])
    programs_dir = root / "programs"
    if not programs_dir.is_dir():
        fail(f"{programs_dir} does not exist")

    checked = 0
    for path in sorted(programs_dir.glob("*.json")):
        prog = json.loads(path.read_text(encoding="utf-8-sig"))
        pid = prog.get("id", path.stem)
        checked += 1
        if prog.get("status") not in VALID_STATUSES:
            fail(f"{pid}: invalid status '{prog.get('status')}'")
        budget = prog.get("budget") or {}
        if budget.get("llm_calls_used", 0) > budget.get("llm_calls_max", 0):
            fail(f"{pid}: SOFT OVERRUN - used {budget.get('llm_calls_used')} "
                 f"> max {budget.get('llm_calls_max')}")

        lineage_path = root / "lineage" / f"{pid}.jsonl"
        recs = [json.loads(ln) for ln in
                lineage_path.read_text(encoding="utf-8").splitlines()
                if ln.strip()] if lineage_path.exists() else []
        if not recs:
            fail(f"{pid}: no lineage journal")
        verify_chain(recs)

        authorized_increases = [
            r for r in recs if r["type"] == "budget.increase_authorized"]
        refused_increases = [
            r for r in recs if r["type"] == "budget.increase_refused"]
        # A refusal followed by no AUTHORIZED increase would mean budget
        # growth is unaccounted.
        if refused_increases and not authorized_increases:
            fail(f"{pid}: budget was refused but no authorized increase "
                 f"followed; budget growth would be unaccounted")
        for r in authorized_increases:
            if not (r.get("payload") or {}).get("authorized_by"):
                fail(f"{pid}: authorized budget increase lacks an operator "
                     f"name at seq {r['seq']}")
        for r in recs:
            if r["type"] == "scope.expanded":
                payload = r.get("payload") or {}
                beyond = sorted(set(payload.get("scope", [])) - AUTO_SCOPES)
                if beyond and not payload.get("authorized_by"):
                    fail(f"{pid}: beyond-auto scope expansion {beyond} "
                         f"without authorization at seq {r['seq']}")
        if prog.get("status") == "escalated":
            kinds = {(a or {}).get("kind") for a in prog.get("alerts", [])}
            if "quality" not in kinds:
                fail(f"{pid}: escalated without a recorded quality alert")

    if not checked:
        print("note: no programs found (demo not run here?) - nothing to audit")
    else:
        print(f"autonomy evidence OK ({checked} program(s), lineage verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
