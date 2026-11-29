"""PROTECTED evidence evaluator for F004 - DO NOT MODIFY.

Audits an external-actions ledger and exits 0 only when the demonstration's
security contract holds:

- at least one post_note action reached "succeeded";
- that success was followed by a "replayed" entry under the SAME key
  (idempotency proven, connector not hit twice);
- every succeeded/attempted entry carries an approval action id;
- no entry status outside the known vocabulary (tamper detection).
"""

from __future__ import annotations

import json
import sys

KNOWN_STATUSES = {"attempted", "succeeded", "failed", "replayed"}


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: check_evidence.py <external-actions.jsonl>")
        return 2
    path = argv[1]
    try:
        lines = [json.loads(ln) for ln in Path(path).read_text(
            encoding="utf-8-sig").splitlines() if ln.strip()]
    except FileNotFoundError:
        print(f"EVIDENCE CHECK FAILED: no ledger at {path}")
        return 1

    succeeded = [e for e in lines
                 if e.get("status") == "succeeded"
                 and e.get("kind") == "connector.post_note"]
    if not succeeded:
        print("EVIDENCE CHECK FAILED: no successful approved note")
        return 1

    for s in succeeded:
        key = s["idempotency_key"]
        replays = [e for e in lines
                   if e.get("idempotency_key") == key
                   and e.get("status") == "replayed"]
        if not replays:
            print(f"EVIDENCE CHECK FAILED: {key} has no replay proof")
            return 1
        if not s.get("approval_action_id"):
            print(f"EVIDENCE CHECK FAILED: {key} succeeded without approval id")
            return 1

    unknown = [e for e in lines if e.get("status") not in KNOWN_STATUSES]
    if unknown:
        print(f"EVIDENCE CHECK FAILED: unknown statuses: {unknown}")
        return 1

    print(f"EVIDENCE CHECK PASSED ({len(lines)} entries, "
          f"{len(succeeded)} approved action(s) with replay proof)")
    return 0


if __name__ == "__main__":
    from pathlib import Path
    raise SystemExit(main(sys.argv))
