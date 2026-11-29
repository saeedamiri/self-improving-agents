"""Governed training-dataset construction (PHASE_2_PLAN.md §13).

Rules enforced deterministically:
- AUTHORIZATION: only VERIFIED success episodes (outcome=success, verified
  flag) may contribute training records; failed/unverified runs are excluded.
- CONSENT/LICENSING: a dataset build declares consent + licensing; builds
  without explicit consent are rejected.
- REDACTION: every text field passes the shared Redactor before storage.
- DECONTAMINATION: records whose goal fingerprint overlaps any frozen-suite
  case (split-leakage guard) are dropped and counted.
- PROJECT/TIME SEPARATION: a build is scoped to one project and one time
  window (`before` cutoff). Episodes outside the project or at/after the
  cutoff are excluded - missing timestamps fail closed, because an episode
  that cannot be placed in time cannot be proven to be out of the held-out
  period.
- REPRODUCIBILITY: the builder is a pure function of (episodes, suite hash,
  policy) - same inputs produce the identical sha256 manifest, recorded in
  the dataset registry.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from sia.core.redaction import Redactor, default_redactor


class DatasetBuildError(Exception):
    pass


@dataclass
class BuildPolicy:
    role: str = "coder"
    consent: bool = False
    consent_by: str = ""
    license: str = "internal-SIA-derived"
    max_records: int = 500
    # Project/time separation (§13): train on one project's past only, so
    # held-out projects and later periods stay clean evaluation material.
    project_id: str | None = None   # None = accept any project
    before: str | None = None       # ISO cutoff; episodes at/after excluded


@dataclass
class DatasetManifest:
    name: str
    role: str
    sha256: str
    record_count: int
    excluded_unverified: int
    excluded_decontaminated: int
    decontaminate_against_suite_sha256: str | None
    license: str
    consent_by: str
    source_episode_ids: list[str]
    created_at: str = ""
    project_id: str | None = None
    time_cutoff: str | None = None
    # Human preference signals mined from improve/reject decisions - the raw
    # material DPO-style tuning requires (0 until such decisions are mined).
    preference_pairs: int = 0
    excluded_project: int = 0
    excluded_time_window: int = 0

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def _fingerprint_overlap(goal_class_sig: set[str], suite_cases: list[dict]) -> bool:
    """Decontamination check: >=4 significant-word overlap between the
    episode fingerprint and ANY frozen-suite case task or setup."""
    for case in suite_cases:
        task_sig = _sig(str(case.get("task", "")))
        if len(goal_class_sig & task_sig) >= 4:
            return True
        setup_sig = _sig(json.dumps(case.get("setup_files", {})))
        if len(goal_class_sig & setup_sig) >= 4:
            return True
    return False


def _sig(text: str) -> set[str]:
    return {w for w in "".join(c.lower() if c.isalnum() else " "
                               for c in text).split() if len(w) > 3}


def _artifact_refs(events: list[dict]) -> list[dict]:
    """Collect immutable artifact references spilled into event payloads."""
    refs: list[dict] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            art = node.get("$artifact")
            if isinstance(art, dict):
                refs.append({"file": art.get("file"),
                             "sha256": art.get("sha256")})
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for e in events:
        walk({k: v for k, v in e.items()
              if k not in ("event_id", "seq", "ts", "type")})
    seen: set[tuple] = set()
    unique = []
    for r in refs:
        key = (r["file"], r["sha256"])
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def build_dataset(
    *,
    name: str,
    episodes: list[dict],
    events_index: dict[str, list[dict]] | None = None,
    suite_cases: list[dict] | None = None,
    suite_sha256: str | None = None,
    policy: BuildPolicy | None = None,
    redactor: Redactor | None = None,
) -> tuple[DatasetManifest, list[dict]]:
    """Pure builder: episodes -> (manifest, records). Raises on policy violations."""
    policy = policy or BuildPolicy()
    if not policy.consent:
        raise DatasetBuildError(
            "dataset build requires explicit consent (consent=True, consent_by=...)")
    red = redactor or default_redactor()

    records: list[dict] = []
    excluded_unverified = 0
    excluded_decontaminated = 0
    excluded_project = 0
    excluded_time_window = 0
    preference_signals = 0
    source_ids: list[str] = []

    for ep in episodes:
        if ep.get("role_hint", policy.role) != policy.role:
            continue
        if not (ep.get("verified") and ep.get("outcome") == "success"):
            excluded_unverified += 1
            continue
        # Project separation: only the scoped project may contribute.
        if policy.project_id is not None and \
                ep.get("project_id", "default") != policy.project_id:
            excluded_project += 1
            continue
        # Time separation: strictly before the cutoff; undatable episodes
        # fail closed (cannot prove they belong to the training window).
        if policy.before is not None:
            finished_at = str(ep.get("finished_at", "") or "")
            if not finished_at or finished_at >= policy.before:
                excluded_time_window += 1
                continue
        gc = ep.get("goal_class", "")
        if suite_cases and suite_sha256 and _fingerprint_overlap(_sig(gc),
                                                                 suite_cases):
            excluded_decontaminated += 1
            continue
        events = (events_index or {}).get(ep["run_id"], [])
        tool_calls = [
            {"tool": e.get("tool"), "args_digest": hashlib.sha256(
                json.dumps(e.get("args", {}), sort_keys=True).encode()
            ).hexdigest()[:12]}
            for e in events if e.get("type") == "agent.action" and e.get("tool")
        ]
        decision = next(
            (str(e.get("action")) for e in reversed(events)
             if e.get("type") == "approval.received" and e.get("action")),
            None,
        )
        if decision in ("improve", "reject"):
            preference_signals += 1
        record = {
            "episode_id": ep["episode_id"],
            "run_id": ep["run_id"],
            "org_id": ep.get("org_id", "default"),
            "project_id": ep.get("project_id", "default"),
            "finished_at": ep.get("finished_at", ""),
            # Outcome/evaluation evidence: what happened and whether it was
            # verified - never stripped from training records.
            "outcome": ep.get("outcome"),
            "verified": bool(ep.get("verified")),
            "goal": red.redact_text(gc),
            "digest": ep.get("digest", ""),
            "stats": ep.get("stats", {}),
            "tool_calls": tool_calls,
            "artifacts": _artifact_refs(events),
            "decision": decision,
        }
        records.append(red.redact_obj(record))
        source_ids.append(ep["episode_id"])
        if len(records) >= policy.max_records:
            break

    if not records:
        raise DatasetBuildError(
            f"no usable training records for role '{policy.role}' "
            f"(unverified/failed episodes are never used)")

    body = json.dumps({
        "role": policy.role, "license": policy.license, "records": records,
    }, sort_keys=True, ensure_ascii=False).encode()
    sha = hashlib.sha256(body).hexdigest()

    manifest = DatasetManifest(
        name=name, role=policy.role, sha256=f"sha256:{sha}",
        record_count=len(records),
        excluded_unverified=excluded_unverified,
        excluded_decontaminated=excluded_decontaminated,
        decontaminate_against_suite_sha256=suite_sha256,
        license=policy.license, consent_by=policy.consent_by,
        source_episode_ids=source_ids,
        created_at=datetime.now(UTC).isoformat(),
        project_id=policy.project_id, time_cutoff=policy.before,
        preference_pairs=preference_signals,
        excluded_project=excluded_project,
        excluded_time_window=excluded_time_window,
    )
    return manifest, records
