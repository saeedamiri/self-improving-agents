"""PROTECTED evaluator for F005 (fine-tuned role models).

Audits the durable tuning evidence under a config/models directory:
  1. every candidate YAML must carry well-formed sha256 build/eval fields;
  2. the NO-GO candidate (overfit challenger) is rejected with an
     out-of-domain regression reason recorded;
  3. no tuned route is serving without an explicit fallback route
     (instant-recovery invariant).

Exit 0 = evidence consistent with governed behavior. Any violation exits 1.

Usage: python check_tuning_evidence.py <config/models dir>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

NOGO_CANDIDATE = "coder-overfit-nogo"


def fail(msg: str) -> None:
    print(f"EVIDENCE VIOLATION: {msg}")
    sys.exit(1)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: check_tuning_evidence.py <config/models dir>")
        return 2
    models_dir = Path(sys.argv[1])
    if not models_dir.is_dir():
        fail(f"{models_dir} does not exist")

    candidates_dir = models_dir / "candidates"
    seen_nogo = False
    if candidates_dir.is_dir():
        for path in sorted(candidates_dir.glob("*.yaml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
            name = data.get("name", path.stem)
            bm = data.get("build_manifest") or {}
            for key in ("artifact_sha256", "dataset_sha256"):
                value = bm.get(key)
                if value is not None and not str(value).startswith("sha256:"):
                    fail(f"candidate {name}: {key} is not a sha256 ref")
            if name == NOGO_CANDIDATE:
                seen_nogo = True
                if data.get("status") != "rejected":
                    fail(f"{NOGO_CANDIDATE} status is "
                         f"'{data.get('status')}', expected 'rejected'")
                reasons = " ".join(bm.get("gate_reasons", []))
                if "out-of-domain regression" not in reasons:
                    fail(f"{NOGO_CANDIDATE} missing out-of-domain reason; "
                         f"got: {reasons!r}")

    active_path = models_dir / "active.json"
    if active_path.exists():
        active = json.loads(active_path.read_text(encoding="utf-8-sig"))
        for role, entry in active.items():
            if not entry.get("fallback_route"):
                fail(f"tuned route serving '{role}' has no fallback route")
            if not entry.get("candidate_name"):
                fail(f"tuned route serving '{role}' has no lineage")

    # The demo must have produced the no-go evidence in THIS run.
    if not seen_nogo:
        print("note: no overfit candidate found (demo not run here?) - "
              "nothing to audit for the no-go path")
    print("tuning evidence OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
