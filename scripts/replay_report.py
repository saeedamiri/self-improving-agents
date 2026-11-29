"""Forensic replay report for a finished SIA run.

Stage 1 exit-gate tool: given ONLY the run's durable records (events.jsonl,
review bundles, artifacts), answer:
  - what happened, in what causal order
  - what every tool actually returned (exit codes, timeouts)
  - what exact model/provider served each call and how many tokens it cost
  - whether every referenced artifact resolves and hashes match
  - which review bundle the human decision was bound to

Usage: python scripts/replay_report.py <run_id>
Exits non-zero if any integrity check fails.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

RUNS = Path("runs")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(run_id: str) -> int:
    log_path = RUNS / run_id / "events.jsonl"
    if not log_path.exists():
        print(f"no event log for run {run_id}")
        return 2

    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    problems: list[str] = []
    print(f"=== replay report: {run_id} ===")
    print(f"events: {len(events)}")

    # -- causal order & sequence continuity -----------------------------------
    seqs = [e.get("seq") for e in events]
    if seqs != sorted(seqs):
        problems.append("sequence numbers are not monotonic")
    ids = {e.get("event_id") for e in events}
    dangling = [
        e["seq"] for e in events if e.get("caused_by") and e["caused_by"] not in ids
    ]
    if dangling:
        problems.append(f"caused_by references missing events: seqs {dangling}")

    # -- typed tool truth -------------------------------------------------------
    tool_results = [e for e in events if e["type"] == "tool.result"]
    untyped = [e["seq"] for e in tool_results if "ok" not in e or "tool" not in e]
    if untyped:
        problems.append(f"untyped tool.result events: {untyped}")
    print(f"tool calls: {len(tool_results)} "
          f"(nonzero exits: {sum(1 for e in tool_results if e.get('exit_code') not in (0, None))}, "
          f"timeouts: {sum(1 for e in tool_results if e.get('timed_out'))})")

    # -- LLM traceability --------------------------------------------------------
    llm_calls = [e for e in events if e["type"] == "llm.call"]
    no_tokens = [e["seq"] for e in llm_calls if e.get("prompt_tokens") is None]
    if no_tokens:
        problems.append(f"llm.call without token usage: {no_tokens}")
    models = Counter(f"{e.get('provider')}/{e.get('model')}" for e in llm_calls)
    parse_failures = sum(1 for e in events if e["type"] == "llm.parse_failure")
    retries = sum(1 for e in events if e["type"] == "llm.retry")
    print(f"llm calls: {len(llm_calls)} by model {dict(models)}; retries={retries} parse_failures={parse_failures}")

    # -- artifact resolution -------------------------------------------------------
    resolved = missing = 0
    for e in events:
        def walk(node):
            nonlocal resolved, missing
            if isinstance(node, dict):
                ref = node.get("$artifact")
                if isinstance(ref, dict):
                    path = log_path.parent / "artifacts" / ref.get("file", "")
                    if not path.exists() or _sha256_file(path) != ref.get("sha256"):
                        missing += 1
                    else:
                        resolved += 1
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
        walk(e)
    print(f"artifact refs: {resolved} resolved, {missing} broken")
    if missing:
        problems.append(f"{missing} artifact references unresolved/hash-mismatched")

    # -- review bundle binding ---------------------------------------------------------
    bundle_events = [e for e in events if e["type"] == "approval.requested"]
    approvals = [e for e in events if e["type"] == "approval.received"]
    for req in bundle_events:
        bundle_path = Path(req.get("review_bundle", ""))
        if not bundle_path.is_absolute():
            bundle_path = Path.cwd() / bundle_path
        if not Path(bundle_path).exists():
            problems.append(f"review bundle missing: {req.get('review_bundle')}")
            continue
        content = json.loads(Path(bundle_path).read_text(encoding="utf-8"))
        recomputed = hashlib.sha256(
            json.dumps(content, indent=2, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
        bound = next((a for a in approvals if a.get("round") == req.get("round")), None)
        if bound and bound.get("review_bundle_sha256") != recomputed:
            problems.append(
                f"round {req.get('round')}: approval hash does not match bundle content"
            )
    print(f"human gates: {len(bundle_events)}, decisions bound: {len(approvals)}")

    # -- outcome ---------------------------------------------------------------------
    finished = [e for e in events if e["type"] == "run.finished"]
    status = finished[-1]["status"] if finished else "(unfinished)"
    print(f"final status: {status}")

    if problems:
        print("\nINTEGRITY PROBLEMS:")
        for p in problems:
            print(f" - {p}")
        return 1
    print("\nintegrity: all checks passed")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
