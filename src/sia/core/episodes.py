"""Episode mining + failure clustering (PHASE_2_PLAN.md §12).

Episodes are redacted learning records assembled from terminal run evidence
(events.jsonl). Mining is DETERMINISTIC code - never model judgment - so the
cause taxonomy cannot be gamed by the system being improved:

  planner | context | tool | environment | worker | evaluator |
  policy | infrastructure

Only VERIFIED outcomes (successful runs) may feed promotion candidates;
failed episodes are evidence for what to learn, never proof that something
works.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

CAUSES = [
    "planner", "context", "tool", "environment", "worker",
    "evaluator", "policy", "infrastructure",
]


def _goal_fingerprint(goal: str) -> str:
    words = "".join(c.lower() if c.isalnum() else " " for c in goal).split()
    return " ".join(words[:6])[:80]


def classify_failure(events: list[dict]) -> str:
    """Deterministic cause attribution from the durable event stream.
    First match wins in priority order (documented taxonomy)."""
    types = {e.get("type") for e in events}
    if any(t.startswith("llm.circuit_open") or t == "llm.retry" for t in types):
        return "infrastructure"
    if "watchdog.triggered" in types:
        return "environment"
    if any(t.startswith("sandbox") and "fail" in t for t in types):
        return "tool"
    escalations = [e for e in events if e.get("type") == "escalation.requested"]
    if escalations and escalations[0].get("source") == "verifier":
        return "evaluator"
    if "plan.validation_failed" in types or "clarification.requested" in types:
        return "planner"
    if any(e.get("type") == "tool.result" and e.get("denial") for e in events):
        return "policy"
    if "fix.applied" in types or "bug.found" in types:
        return "worker"
    if "test.completed" in types:
        return "evaluator"
    return "worker"


def mine_episode(run_id: str, run_root: Path) -> dict | None:
    """Build one Episode record from runs/<id>/events.jsonl (terminal only)."""
    path = Path(run_root) / run_id / "events.jsonl"
    if not path.exists():
        return None
    events: list[dict] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if not events:
        return None

    goal = ""
    project_id = "default"
    final_status: str | None = None
    failed_event = False
    decision: str | None = None
    last_ts = ""
    stats = {"test_rounds": 0, "fixes_applied": 0, "llm_calls": 0}
    for e in events:
        t = e.get("type")
        if e.get("ts"):
            last_ts = str(e["ts"])
        if t == "run.created":
            goal = str(e.get("goal", ""))
            repo = str(e.get("repo_path", "") or "")
            if repo:
                project_id = Path(repo).name or "default"
            elif e.get("project_id"):
                project_id = str(e["project_id"])
        elif t == "approval.received" and e.get("action"):
            decision = str(e["action"])
        elif t == "test.started":
            stats["test_rounds"] += 1
        elif t == "fix.applied":
            stats["fixes_applied"] += 1
        elif t == "llm.call":
            stats["llm_calls"] += 1
        elif t == "run.failed":
            failed_event = True
        elif t == "run.finished":
            final_status = str(e.get("status", ""))
    if final_status is None:
        # Non-terminal run: unusable as learning evidence either way.
        outcome = "unverified"
    else:
        outcome = "success" if final_status == "completed" else (
            "failed" if final_status in ("failed", "rejected") else "other")

    record = {
        "episode_id": f"ep-{run_id}",
        "run_id": run_id,
        "org_id": "default",
        "project_id": project_id,
        "finished_at": last_ts,
        "decision": decision,
        "outcome": outcome,
        "verified": outcome == "success",
        "cause": None if outcome == "success" else classify_failure(events),
        "goal_class": _goal_fingerprint(goal),
        "stats": stats,
        "digest": f"{outcome}:{_goal_fingerprint(goal)}",
        "events_ref": str(path),
    }
    _ = failed_event
    return record


def mine_runs(run_ids: list[str], run_root: Path,
              store_dir: Path) -> list[dict]:
    """Mine episodes and persist them under store_dir (append/update)."""
    store_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for rid in run_ids:
        rec = mine_episode(rid, run_root)
        if rec is None:
            continue
        (store_dir / f"{rec['episode_id']}.json").write_text(
            json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
        out.append(rec)
    return out


def load_episodes(store_dir: Path) -> list[dict]:
    out = []
    for p in sorted(Path(store_dir).glob("ep-*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8-sig")))
        except json.JSONDecodeError:
            continue
    return out


@dataclass
class FailureCluster:
    cause: str
    goal_class: str
    episode_ids: list[str]
    sample_digest: str
    size: int


def _token_jaccard(a: str, b: str) -> float:
    wa = set(a.lower().split())
    wb = set(b.lower().split())
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def cluster_failures(episodes: list[dict], *, min_size: int = 2,
                     similarity: float = 0.5) -> list[FailureCluster]:
    """Group failed episodes by cause with TOLERANT task similarity: real
    goals vary in wording ("countdown script printing liftoff" vs "timer ...
    banner"), so exact fingerprint equality would fragment clusters. A failed
    episode joins an existing same-cause cluster when their goal-class tokens
    overlap by >= `similarity` Jaccard."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    reps: dict[tuple[str, str], str] = {}
    for e in episodes:
        if e.get("outcome") != "failed" or not e.get("cause"):
            continue
        gcls = e.get("goal_class", "")
        placed_key = None
        for cause, rep_gcls in list(groups):
            if cause == e["cause"] and _token_jaccard(rep_gcls, gcls) >= similarity:
                placed_key = (cause, rep_gcls)
                break
        if placed_key is None:
            placed_key = (e["cause"], gcls)
            groups[placed_key] = []
            reps[placed_key] = gcls
        groups[placed_key].append(e)
    clusters = [
        FailureCluster(
            cause=cause, goal_class=rep_gcls,
            episode_ids=[e["episode_id"] for e in members],
            sample_digest=members[-1]["digest"], size=len(members),
        )
        for (cause, rep_gcls), members in sorted(groups.items())
    ]
    return [c for c in clusters if c.size >= min_size]


def summarize_clusters(clusters: list[FailureCluster]) -> list[dict]:
    return [
        {**c.__dict__, "episode_count": len(c.episode_ids)}
        for c in sorted(clusters, key=lambda x: (-x.size, x.cause))
    ]


_ = Counter
