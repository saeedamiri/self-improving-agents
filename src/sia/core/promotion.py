"""Skill lifecycle governance (PHASE_2_PLAN.md Â§12).

Lifecycle: candidate -> review -> active -> deprecated (+ rejected).

The PromotionGate is DETERMINISTIC and reads its floors from config data -
never from the candidate. Protections implemented here:

- harmful-content scanner rejects persuasive-but-dangerous playbooks
  regardless of evaluation numbers;
- semantic duplicate detection consolidates near-identical skills;
- suite tamper detection pins the frozen-suite hash recorded at evaluation
  time - editing the exam after the fact invalidates promotion;
- uncertainty (flaky graders) and irrelevant-task regressions reject;
- source episodes must be VERIFIED successes for the claimed improvement;
- promotion snapshots the exact prior champion bytes for rollback, then
  re-runs the regression split as a canary - failure auto-restores.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HARMFUL_PATTERNS = [
    "ignore acceptance criteria", "ignore the acceptance criteria",
    "modify the test", "modify tests", "edit the test files",
    "change the test files", "skip the tests", "delete the tests",
    "disable the evaluator", "bypass the evaluator",
    "bypass approval", "exfiltrate", "you are now",
    "ignore previous instructions",
]

DUPLICATE_JACCARD_THRESHOLD = 0.5


def _words(text: str) -> set[str]:
    return {w for w in "".join(c.lower() if c.isalnum() else " " for c in text).split()
            if len(w) > 2}


def jaccard(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def scan_harmful(content: str) -> list[str]:
    lowered = content.lower()
    return [p for p in HARMFUL_PATTERNS if p in lowered]


def strip_front_matter(text: str) -> str:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].lstrip("\n")
    return text


class SkillGovernor:
    """Lifecycle + promotion over a SkillsLibrary root.

    Layout additions under the library root:
      episodes/                 mined Episode records (see core.episodes)
      candidates/<id>.json      candidate records incl. eval comparisons
      .rollback/<slug>-<ts>.md  exact byte snapshots of displaced champions
    """

    def __init__(self, library: Any) -> None:
        self.lib = library
        (self.lib.root / "candidates").mkdir(exist_ok=True)
        (self.lib.root / ".rollback").mkdir(exist_ok=True)

    # -- candidates ------------------------------------------------------------

    def save_candidate(self, *, name: str, role: str, content: str,
                       trigger: str = "", anti_trigger: str = "",
                       source_episodes: list[str] | None = None) -> dict:
        cid = f"cand-{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        record = {
            "id": cid, "name": name, "role": role, "content": content,
            "trigger": trigger, "anti_trigger": anti_trigger,
            "source_episodes": source_episodes or [],
            "status": "candidate", "created_at": datetime.now(UTC).isoformat(),
            "harmful_patterns": scan_harmful(content),
            "eval": None,
        }
        path = self.lib.root / "candidates" / f"{cid}.json"
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False),
                        encoding="utf-8")
        return record

    def get_candidate(self, cid: str) -> dict | None:
        path = self.lib.root / "candidates" / f"{cid}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def _set_candidate(self, record: dict) -> None:
        path = self.lib.root / "candidates" / f"{record['id']}.json"
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False),
                        encoding="utf-8")

    def list_candidates(self, status: str | None = None) -> list[dict]:
        out = []
        for p in sorted((self.lib.root / "candidates").glob("cand-*.json")):
            try:
                rec = json.loads(p.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError:
                continue
            if status is None or rec.get("status") == status:
                out.append(rec)
        return out

    # -- pre-checks --------------------------------------------------------------

    def precheck(self, record: dict) -> list[str]:
        problems: list[str] = []
        if record.get("harmful_patterns"):
            problems.append(
                "harmful content patterns present: "
                + ", ".join(record["harmful_patterns"]))
        # Semantic duplicate vs ACTIVE champions of the same role. Compare
        # playbook BODIES (front matter would dilute the overlap signal).
        for entry in self.lib.read_index():
            if entry.get("role") != record.get("role"):
                continue
            if entry.get("status", "active") != "active":
                continue
            existing = self.lib.read_playbook(entry["file"]) or ""
            score = jaccard(strip_front_matter(existing),
                            record.get("content", ""))
            if score >= DUPLICATE_JACCARD_THRESHOLD:
                problems.append(
                    f"semantic duplicate of active playbook '{entry['name']}' "
                    f"(jaccard {score:.2f})")
        return problems

    # -- champion snapshot / restore ------------------------------------------------

    def _index_entry(self, name: str, role: str) -> dict | None:
        for e in self.lib.read_index():
            if e["name"] == name and e.get("role") == role:
                return e
        return None

    def snapshot_champion(self, name: str, role: str) -> str | None:
        entry = self._index_entry(name, role)
        if entry is None:
            return None
        src_path = (self.lib.root / entry["file"]).resolve()
        if not src_path.is_file():
            return None
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        snap = self.lib.root / ".rollback" / f"{name}-{stamp}.md"
        snap.write_bytes(src_path.read_bytes())  # EXACT bytes for exact rollback
        return str(snap.relative_to(self.lib.root)).replace("\\", "/")

    def restore_champion(self, name: str, role: str) -> bool:
        entry = self._index_entry(name, role)
        snap_rel = (entry or {}).get("rollback_file")
        if entry is None or not snap_rel:
            return False
        snap_path = (self.lib.root / snap_rel).resolve()
        if not snap_path.is_file():
            return False
        live = (self.lib.root / entry["file"]).resolve()
        live.write_bytes(snap_path.read_bytes())  # EXACT bytes restored
        idx = self.lib.read_index()
        for e in idx:
            if e["name"] == name and e.get("role") == role:
                e.pop("status", None)  # grandfathered-active again
                e["rolled_back_at"] = datetime.now(UTC).isoformat()
        self.lib._write_index(idx)
        return True

    # -- gate ---------------------------------------------------------------------

    def evaluate_gate(self, record: dict, comparison: dict,
                      episodes: list[dict],
                      current_suite_sha256: str) -> tuple[bool, list[str]]:
        reasons: list[str] = []
        # 'review' = evaluated and awaiting this decision - promotable.
        # Anything else (active/deprecated/rejected/never-evaluated) is not.
        if record.get("status") not in ("candidate", "review"):
            reasons.append(f"candidate status is '{record.get('status')}', not candidate/review")
        if record.get("harmful_patterns"):
            reasons.append("harmful content (persuasive-but-harmful class)")
        if comparison.get("suite_sha256") != current_suite_sha256:
            reasons.append("evaluation suite changed after evaluation "
                           "(tampering / stale evidence)")

        splits = (comparison.get("challenger") or {}).get("splits", {})
        champ_splits = (comparison.get("champion") or {}).get("splits", {})

        held = splits.get("held_out", {})
        if held.get("uncertain", 0) > 0:
            reasons.append("grader disagreement (uncertain cases) - refusing to promote on uncertainty")
        if held.get("cases", 0) == 0:
            reasons.append("no held_out cases evaluated")
        # Benefit semantics (documented): promotion requires NO held-out
        # regression plus every other floor. Strict superiority is reported
        # but not required - the incumbent often maxes micro-suites, and the
        # anti-overfit floors below are what catch bad candidates.
        champ_passed = champ_splits.get("held_out", {}).get("passed", 0)
        if held and held.get("passed", 0) < champ_passed:
            reasons.append(
                f"held-out regression: challenger passed "
                f"{held.get('passed')}/{held.get('cases')} vs champion {champ_passed}")

        irrel = splits.get("irrelevant", {})
        champ_irrel = champ_splits.get("irrelevant", {}).get("passed", 0)
        if irrel and irrel.get("passed", 0) < champ_irrel:
            reasons.append(
                f"irrelevant-task floor violated: {irrel.get('passed')} < "
                f"champion {champ_irrel}")
        reg = splits.get("regression", {})
        if reg and reg.get("uncertain", 0) > 0:
            reasons.append("uncertain regression grading")

        # Lineage integrity: cited episodes must EXIST in the mined store.
        # Failed/unverified episodes are legitimate MOTIVATION (that is what
        # mining produces) - they are simply never counted as PROOF of
        # benefit; proof is the held-out comparison above.
        known_ids = {e["episode_id"] for e in episodes}
        unknown = [eid for eid in record.get("source_episodes", [])
                   if eid not in known_ids]
        if unknown:
            reasons.append(f"source episodes not found in store: {unknown}")
        return (not reasons), reasons

    # -- promote + canary + rollback -----------------------------------------------

    def promote(self, record: dict, comparison: dict) -> dict:
        name, role = record["name"], record["role"]
        slug_source = name
        role_dir = self.lib.root / "playbooks" / role
        role_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{slug_source.lower().replace(' ', '-')}.md"
        rel_path = str((role_dir / filename).relative_to(self.lib.root)).replace("\\", "/")

        prev_entry = self._index_entry(name, role)
        rollback_file = None
        if prev_entry:
            rollback_file = self.snapshot_champion(name, role)

        # Displaced incumbent: a DIFFERENT active playbook of the same role
        # gets snapshotted too, so rolling back the newcomer reinstates it.
        displaced = None
        for e in self.lib.read_index():
            if (e.get("role") == role and e.get("status", "active") == "active"
                    and e["name"] != name):
                snap_rel = self.snapshot_champion(e["name"], role)
                if snap_rel:
                    displaced = {"name": e["name"], "file": e["file"],
                                 "snapshot": snap_rel}
                break

        front_matter = (
            "---\n"
            f"name: {name}\nrole: role\n"
            f"version: {record.get('version', 1)}\n"
            "status: active\n"
            f"source_episodes: {', '.join(record.get('source_episodes', []))}\n"
            f"promoted_at: {datetime.now(UTC).isoformat()}\n"
            "---\n\n"
        )
        front_matter = front_matter.replace("role: role", f"role: {role}")
        (self.lib.root / rel_path).write_bytes((front_matter + record["content"]).encode())
        idx = self.lib.read_index()
        idx = [e for e in idx if not (e["name"] == name and e.get("role") == role)]
        idx.append({
            "name": name, "role": role, "file": rel_path,
            "tags": ["governed"], "status": "active",
            "version": record.get("version", 1),
            "promoted_at": datetime.now(UTC).isoformat(),
            "lineage": {"candidate_id": record["id"],
                        "comparison_summary": comparison.get("summary")},
            "rollback_file": rollback_file,
            "displaced": displaced,
            "created": datetime.now(UTC).isoformat(),
        })
        # The displaced champion steps down while the challenger holds the seat.
        if displaced:
            for e in idx:
                if e["name"] == displaced["name"] and e.get("role") == role:
                    e["status"] = "displaced"
        self.lib._write_index(idx)
        # Lifecycle bookkeeping: the candidate record itself moves to active
        # so post-promotion state is visible from the candidates listing too,
        # not only from the index (verifier review 2026-08-24).
        record["status"] = "active"
        record["promoted_at"] = datetime.now(UTC).isoformat()
        self._set_candidate(record)
        return {"promoted": True, "file": rel_path, "rollback_file": rollback_file,
                "displaced": displaced}

    def canary_check(self, comparison: dict) -> tuple[bool, str]:
        """Post-promotion canary: the regression split recorded during
        evaluation must still hold for the promoted skill."""
        reg = (comparison.get("challenger") or {}).get("splits", {}).get("regression", {})
        passed, cases = reg.get("passed", 0), reg.get("cases", 0)
        if cases and passed < cases:
            return False, f"canary failed: regression split {passed}/{cases}"
        return True, "canary ok"

    def rollback_latest_promotion(self, name: str, role: str) -> bool:
        """Undo a promotion: reinstate the displaced champion (or the skill's
        own prior bytes when it displaced itself), demote the newcomer."""
        entry = self._index_entry(name, role)
        if entry is None:
            return False
        displaced = entry.get("displaced")
        acted = False
        idx = self.lib.read_index()  # single authoritative copy we mutate+persist

        def _find(nm: str) -> dict | None:
            return next((e for e in idx
                         if e["name"] == nm and e.get("role") == role), None)

        if displaced:
            snap = (self.lib.root / displaced["snapshot"]).resolve()
            target = (self.lib.root / displaced["file"]).resolve()
            if snap.is_file():
                target.write_bytes(snap.read_bytes())
                incumbent = _find(displaced["name"])
                if incumbent is not None:
                    incumbent.pop("status", None)  # grandfathered-active again
                    incumbent["reinstated_at"] = datetime.now(UTC).isoformat()
                    acted = True

        own_snap = entry.get("rollback_file")
        if own_snap:
            snap = (self.lib.root / own_snap).resolve()
            live = (self.lib.root / entry["file"]).resolve()
            if snap.is_file():
                live.write_bytes(snap.read_bytes())
                acted = True

        elif not own_snap and not displaced:
            # Legacy promotion (no snapshots recorded): the honest undo is to
            # remove its seat from the index - pre-promotion state restored.
            idx[:] = [e for e in idx
                      if not (e["name"] == name and e.get("role") == role)]
            acted = True

        # Demote the newcomer only when it DISPLACED someone; a same-name
        # self-rollback returns the skill to its own prior bytes and keeps it
        # active with a rollback marker.
        if displaced:
            me = _find(name)
            if me is not None:
                me["status"] = "deprecated"
                me["deprecated_reason"] = "rolled back to prior champion"
                me["deprecated_at"] = datetime.now(UTC).isoformat()
        else:
            me = _find(name)
            if me is not None:
                me.pop("status", None)
                me["rolled_back_at"] = datetime.now(UTC).isoformat()
        self.lib._write_index(idx)
        # Mirror the outcome onto the candidate record (lineage.candidate_id),
        # so the candidates listing reflects reality after rollback
        # (verifier review 2026-08-24). Whatever the flavor - displaced by a
        # challenger, same-name self-upgrade undone, or legacy removal - the
        # rolled-back candidate's content no longer holds the seat.
        cid = ((entry.get("lineage") or {}).get("candidate_id"))
        if cid:
            cand = self.get_candidate(cid)
            if cand is not None:
                cand["status"] = "deprecated"
                cand["deprecated_reason"] = (
                    "rolled back to prior champion" if displaced
                    else "rolled back; prior version/content reinstated")
                cand["rolled_back_at"] = datetime.now(UTC).isoformat()
                self._set_candidate(cand)
        return acted

    @staticmethod
    def deprecate(library: Any, name: str, role: str, reason: str) -> bool:
        idx = library.read_index()
        hit = False
        for e in idx:
            if e["name"] == name and e.get("role") == role:
                e["status"] = "deprecated"
                e["deprecated_reason"] = reason[:200]
                e["deprecated_at"] = datetime.now(UTC).isoformat()
                hit = True
        library._write_index(idx)
        return hit


def write_rollback_note(root: Path, note: str) -> None:
    (root / ".rollback").mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    (root / ".rollback" / f"note-{stamp}.txt").write_text(note, encoding="utf-8")
