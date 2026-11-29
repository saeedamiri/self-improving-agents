"""Bounded continuous autonomy (PHASE_2_PLAN.md §14): long-running programs.

A Program is a governed unit of multi-day autonomous work: hierarchical
goal -> milestones -> executed steps, under a hard budget, with
checkpointing, periodic human review, escalation and immutable lineage.

Authority stays outside candidate control - this module enforces:

- budget exhaustion pauses work (never soft-overruns);
- repeated failures ESCALATE to a human instead of looping;
- periodic human review pauses the program when overdue;
- scope expansion / budget increases / evaluator changes / deployment /
  global promotion all require an explicit `authorized_by` operator;
- every mutation appends a hash-chained lineage record (tamper-evident);
- checkpoints snapshot the full state and roll back byte-exact.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sia.core.autonomy.monitors import Alert, check_policy_stale
from sia.core.autonomy.proposals import (
    AUTO_SCOPES,
    MAX_AUTO_COST_CALLS,
    MAX_CONSECUTIVE_FAILURES,
    Proposal,
    check_eligible,
)

AUTONOMY_DIR = Path("config/autonomy")

PROGRAM_STATUSES = (
    "active", "paused", "awaiting_review", "escalated",
    "completed", "cancelled",
)


class ProgramError(RuntimeError):
    pass


class ProgramClosed(ProgramError):
    pass


class BudgetExhausted(ProgramError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


TERMINAL_STATUSES = ("completed", "cancelled")


def _snapshot_state(prog: Program) -> dict:
    """The FULL mutable state a checkpoint must capture so a rollback is
    byte-exact: run status, milestones, budget, metrics, the periodic-review
    clock AND shadow admissions (evidence recorded after the checkpoint
    would otherwise survive a rollback that claims to undo it)."""
    return {
        "status": prog.status,
        "milestones": [asdict(m) for m in prog.milestones],
        "budget": prog.budget.to_dict(),
        "metrics_history": copy.deepcopy(prog.metrics_history),
        "last_review_at": prog.last_review_at,
        "shadow_admissions": copy.deepcopy(prog.shadow_admissions),
    }


# -- durable records --------------------------------------------------------------


@dataclass
class Milestone:
    id: str
    title: str
    status: str = "pending"      # pending|active|done|failed|blocked
    depends_on: list[str] = field(default_factory=list)
    attempts: int = 0
    consecutive_failures: int = 0


@dataclass
class Budget:
    llm_calls_max: int
    llm_calls_used: int = 0
    days_max: int = 5
    days_used: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Checkpoint:
    seq: int
    ts: str
    note: str
    state_sha256: str            # digest of the snapshotted program state
    snapshot: dict = field(default_factory=dict)   # FULL mutable-state copy


@dataclass
class Program:
    id: str
    goal: str
    kind: str                    # maintenance | research | improvement
    proposal_id: str
    risk: str = "low"
    scope: list[str] = field(default_factory=list)
    status: str = "active"
    milestones: list[Milestone] = field(default_factory=list)
    budget: Budget = field(default_factory=lambda: Budget(llm_calls_max=40))
    checkpoints: list[Checkpoint] = field(default_factory=list)
    alerts: list[dict] = field(default_factory=list)
    protected: dict = field(default_factory=dict)   # suite sha, evaluator files
    policy_fingerprint: str = ""                    # bundle identity at admission
    created_at: str = ""
    created_by: str = ""
    last_review_at: str = ""
    review_interval_days: int = 7
    metrics_history: list[dict] = field(default_factory=list)
    shadow_admissions: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @staticmethod
    def from_dict(d: dict) -> Program:
        fields = Program.__dataclass_fields__
        data = {k: v for k, v in d.items() if k in fields}
        data["milestones"] = [Milestone(**m) for m in data.get("milestones", [])]
        data["budget"] = Budget(**data["budget"])
        data["checkpoints"] = [Checkpoint(**c) for c in data.get("checkpoints", [])]
        return Program(**data)


class ProgramStore:
    """Durable program state + tamper-evident lineage journal.

    Layout under root:
      programs/<id>.json     the ONE authoritative state document
      index.json             flat listing (id, goal, status, updated_at)
      lineage/<id>.jsonl     append-only hash-chained mutation journal
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root or AUTONOMY_DIR)
        (self.root / "programs").mkdir(parents=True, exist_ok=True)
        (self.root / "lineage").mkdir(parents=True, exist_ok=True)

    def _prog_path(self, pid: str) -> Path:
        return self.root / "programs" / f"{pid}.json"

    def _lineage_path(self, pid: str) -> Path:
        return self.root / "lineage" / f"{pid}.jsonl"

    # -- lineage ------------------------------------------------------------------

    def append(self, pid: str, event_type: str,
               payload: dict | None = None) -> dict:
        path = self._lineage_path(pid)
        prev_hash = ""
        seq = 0
        if path.exists():
            lines = [ln for ln in
                     path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if lines:
                last = json.loads(lines[-1])
                seq = int(last["seq"])
                prev_hash = last["hash"]
        rec = {
            "seq": seq + 1, "ts": _iso(_now()), "type": event_type,
            "payload": payload or {}, "prev_hash": prev_hash,
        }
        rec["hash"] = hashlib.sha256(
            _canonical({k: v for k, v in rec.items()}).encode()).hexdigest()
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def read_lineage(self, pid: str) -> list[dict]:
        path = self._lineage_path(pid)
        if not path.exists():
            return []
        return [json.loads(ln) for ln in
                path.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def verify_lineage(self, pid: str) -> tuple[bool, str]:
        recs = self.read_lineage(pid)
        prev = ""
        for r in recs:
            expected = hashlib.sha256(_canonical(
                {k: v for k, v in r.items() if k != "hash"}).encode()).hexdigest()
            if r.get("prev_hash") != prev:
                return False, f"chain break at seq {r.get('seq')}"
            if r.get("hash") != expected:
                return False, f"hash mismatch at seq {r.get('seq')}"
            prev = r["hash"]
        return True, f"{len(recs)} records verified"

    # -- CRUD -----------------------------------------------------------------------

    def save(self, prog: Program) -> None:
        prog.alerts = prog.alerts[-200:]
        self._prog_path(prog.id).write_text(
            json.dumps(prog.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8")
        idx = self.read_index()
        idx = [e for e in idx if e["id"] != prog.id]
        idx.append({"id": prog.id, "goal": prog.goal, "kind": prog.kind,
                    "status": prog.status, "updated_at": _iso(_now())})
        (self.root / "index.json").write_text(
            json.dumps(sorted(idx, key=lambda e: e["id"]), indent=2),
            encoding="utf-8")

    def load(self, pid: str) -> Program | None:
        p = self._prog_path(pid)
        if not p.exists():
            return None
        return Program.from_dict(json.loads(p.read_text(encoding="utf-8-sig")))

    def list_programs(self, status: str | None = None) -> list[Program]:
        out = []
        for p in sorted((self.root / "programs").glob("*.json")):
            try:
                prog = Program.from_dict(json.loads(p.read_text("utf-8-sig")))
            except (json.JSONDecodeError, TypeError):
                continue
            if status is None or prog.status == status:
                out.append(prog)
        return out

    def read_index(self) -> list[dict]:
        p = self.root / "index.json"
        if not p.exists():
            return []
        return json.loads(p.read_text("utf-8-sig"))


# -- governor -----------------------------------------------------------------------


class AutonomyGovernor:
    """The deterministic authority over programs. Every mutating call both
    updates the authoritative state AND appends a lineage record."""

    def __init__(self, store: ProgramStore | None = None) -> None:
        self.store = store or ProgramStore()

    # -- creation -------------------------------------------------------------------

    def create_program(
        self, proposal: Proposal, *, goal: str | None = None,
        milestones: list[Milestone] | None = None,
        budget_calls: int | None = None, days_max: int = 5,
        review_interval_days: int = 7, now: str | None = None,
        policy_fingerprint: str = "", protected: dict | None = None,
    ) -> Program:
        ok, reasons = check_eligible(proposal)
        if proposal.status == "duplicate":
            reasons.append(f"proposal is a duplicate ({proposal.reasons})")
            ok = False
        if not ok:
            proposal.status = "rejected"
            proposal.reasons = reasons
            raise ProgramError(
                "ineligible proposal: " + "; ".join(reasons))
        total_cost = budget_calls or proposal.cost_estimate_calls
        prog = Program(
            id=f"pgm-{uuid.uuid4().hex[:10]}",
            goal=goal or proposal.title,
            kind=proposal.kind, proposal_id=proposal.id, risk=proposal.risk,
            scope=list(proposal.scope), status="active",
            milestones=[copy.deepcopy(m) for m in (milestones or [
                Milestone(id="m1", title=proposal.title)])],
            budget=Budget(llm_calls_max=min(MAX_AUTO_COST_CALLS * 4,
                                            total_cost)),
            protected=dict(protected or {}),
            policy_fingerprint=policy_fingerprint,
            created_at=now or _iso(_now()), created_by="autonomy-governor",
            last_review_at=now or _iso(_now()),
            review_interval_days=max(1, review_interval_days))
        # Creation checkpoint #0 carries a REAL snapshot: rolling back to
        # the pristine pre-work state must be possible (verifier acceptance
        # fix 2026-08-25 - a digest-only checkpoint could never restore).
        prog.checkpoints.append(Checkpoint(
            seq=0, ts=now or _iso(_now()), note="program creation",
            state_sha256=hashlib.sha256(_canonical(
                _snapshot_state(prog)).encode()).hexdigest(),
            snapshot=_snapshot_state(prog)))
        self.store.save(prog)
        self.store.append(prog.id, "program.created", {
            "proposal_id": proposal.id, "risk": prog.risk,
            "scope": prog.scope, "budget": prog.budget.to_dict()})
        return prog

    # -- internal guards --------------------------------------------------------------

    def _live(self, prog: Program) -> Program:
        loaded = self.store.load(prog.id)
        if loaded is None:
            raise ProgramError(f"program {prog.id} not found")
        return loaded

    def _ensure_open(self, prog: Program, action: str) -> None:
        """Terminality: a completed/cancelled program accepts NO mutations
        (verifier acceptance fix 2026-08-25 - several mutating paths used to
        bypass this)."""
        if prog.status in TERMINAL_STATUSES:
            raise ProgramClosed(
                f"cannot {action}: program {prog.id} is {prog.status}")

    def _ensure_workable(self, prog: Program, action: str) -> None:
        """Human control: WORK may only progress on an active program -
        escalated/awaiting_review states gate it behind a named review."""
        self._ensure_open(prog, action)
        if prog.status == "escalated":
            raise ProgramClosed(
                f"cannot {action}: program {prog.id} escalated - "
                f"human review required")
        if prog.status == "awaiting_review":
            raise ProgramClosed(
                f"cannot {action}: program {prog.id} awaits periodic "
                f"human review")

    def _alert(self, prog: Program, alert: Alert) -> None:
        alert.program_id = prog.id
        alert.seq = len(prog.alerts) + 1
        prog.alerts.append(alert.to_dict())
        self.store.append(prog.id, "monitor.alert",
                          {"kind": alert.kind, "severity": alert.severity,
                           "message": alert.message})

    # -- execution ---------------------------------------------------------------------

    def next_milestone(self, prog: Program) -> Milestone | None:
        """First pending milestone whose dependencies are done."""
        done = {m.id for m in prog.milestones if m.status == "done"}
        for m in prog.milestones:
            if m.status == "pending" and \
                    all(d in done for d in m.depends_on):
                return m
        return None

    def start_milestone(self, prog: Program, milestone_id: str,
                        *, cost_calls: int = 1) -> Milestone:
        prog = self._live(prog)
        self._ensure_workable(prog, "start work")
        m = next((x for x in prog.milestones if x.id == milestone_id), None)
        if m is None:
            raise ProgramError(f"milestone '{milestone_id}' not found")
        if m.status == "blocked":
            raise ProgramError(
                f"milestone '{milestone_id}' is blocked by a dependency change")
        if prog.budget.llm_calls_used + cost_calls > prog.budget.llm_calls_max:
            self._alert(prog, Alert(
                program_id=prog.id, kind="cost", severity="critical",
                message=f"budget exhausted: requested {cost_calls} calls at "
                        f"{prog.budget.llm_calls_used}/"
                        f"{prog.budget.llm_calls_max}"))
            prog.status = "paused"
            prog.budget.days_used += 1
            self.store.save(prog)
            self.store.append(prog.id, "budget.exhausted", {})
            raise BudgetExhausted(
                f"budget exhausted ({prog.budget.llm_calls_used}/"
                f"{prog.budget.llm_calls_max}); program paused")
        m.status = "active"
        m.attempts += 1
        prog.budget.llm_calls_used += cost_calls
        self.store.save(prog)
        self.store.append(prog.id, "milestone.started",
                          {"milestone": m.id, "attempt": m.attempts})
        return m

    def complete_milestone(self, prog: Program, milestone_id: str,
                           *, result: dict | None = None) -> Program:
        prog = self._live(prog)
        self._ensure_workable(prog, "complete work")
        m = next((x for x in prog.milestones if x.id == milestone_id), None)
        if m is None:
            raise ProgramError(f"milestone '{milestone_id}' not found")
        # Honest budgets: a milestone may only complete from 'active' - i.e.
        # it was STARTED through start_milestone and its cost was CHARGED.
        # Marking pending milestones done used to bypass the budget entirely
        # (verifier acceptance fix 2026-08-25).
        if m.status != "active":
            raise ProgramError(
                f"milestone '{milestone_id}' is '{m.status}', not active - "
                f"start (and pay for) it before completing")
        m.status = "done"
        m.consecutive_failures = 0
        prog.metrics_history.append({
            "ts": _iso(_now()), "milestone": m.id,
            **(result or {})})
        if all(x.status == "done" for x in prog.milestones):
            prog.status = "completed"
        self.store.save(prog)
        self.store.append(prog.id, "milestone.completed",
                          {"milestone": m.id, "result": result or {}})
        return prog

    def fail_milestone(self, prog: Program, milestone_id: str) -> Program:
        """Record a failure; escalate after repeated consecutive failures."""
        prog = self._live(prog)
        self._ensure_workable(prog, "record failure")
        m = next((x for x in prog.milestones if x.id == milestone_id), None)
        if m is None:
            raise ProgramError(f"milestone '{milestone_id}' not found")
        if m.status != "active":
            raise ProgramError(
                f"milestone '{milestone_id}' is '{m.status}', not active - "
                f"only a started attempt can fail")
        m.consecutive_failures += 1
        if m.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            m.status = "blocked"
            prog.status = "escalated"
            self._alert(prog, Alert(
                program_id=prog.id, kind="quality", severity="critical",
                message=f"milestone '{m.id}' failed "
                        f"{m.consecutive_failures} times consecutively - "
                        f"escalating to human"))
            self.store.append(prog.id, "program.escalated",
                              {"milestone": m.id})
        else:
            m.status = "pending"
            self.store.append(prog.id, "milestone.failed",
                              {"milestone": m.id,
                               "consecutive": m.consecutive_failures})
        self.store.save(prog)
        return prog

    # -- checkpointing --------------------------------------------------------------------

    def checkpoint(self, prog: Program, note: str,
                   *, now: str | None = None) -> Checkpoint:
        prog = self._live(prog)
        self._ensure_open(prog, "checkpoint")
        snapshot = _snapshot_state(prog)
        cp = Checkpoint(
            seq=len(prog.checkpoints), ts=now or _iso(_now()), note=note[:200],
            state_sha256=hashlib.sha256(_canonical(snapshot).encode())
            .hexdigest(),
            snapshot=snapshot)
        prog.checkpoints.append(cp)
        self.store.save(prog)
        self.store.append(prog.id, "checkpoint.taken",
                          {"seq": cp.seq, "note": cp.note,
                           "state_sha256": cp.state_sha256})
        return cp

    def restore_checkpoint(self, prog: Program, seq: int) -> Program:
        """Byte-exact rollback: the mutable state (milestones, budget,
        metrics, review clock, shadow admissions, run status) is replaced
        by the checkpoint's snapshot. Cancelled programs are terminal and
        can never be resurrected."""
        prog = self._live(prog)
        # Cancelled is ABSOLUTELY terminal - no resurrection. Completed
        # programs may only be reopened by this explicit operator rollback.
        if prog.status == "cancelled":
            raise ProgramClosed(
                f"cannot restore: program {prog.id} is cancelled")
        cp = next((c for c in prog.checkpoints if c.seq == seq), None)
        if cp is None:
            raise ProgramError(f"checkpoint #{seq} not found on {prog.id}")
        digest = hashlib.sha256(_canonical(cp.snapshot).encode()).hexdigest()
        if digest != cp.state_sha256:
            raise ProgramError(
                f"checkpoint #{seq} snapshot corrupted "
                f"(digest mismatch) - refusing to restore")
        snap = cp.snapshot
        prog.milestones = [Milestone(**m) for m in snap["milestones"]]
        prog.budget = Budget(**snap["budget"])
        prog.metrics_history = copy.deepcopy(snap["metrics_history"])
        prog.last_review_at = snap.get("last_review_at", prog.last_review_at)
        prog.shadow_admissions = copy.deepcopy(
            snap.get("shadow_admissions", []))
        if snap["status"] in ("active", "paused"):
            prog.status = "active"
        else:
            prog.status = snap["status"]
        self.store.save(prog)
        self.store.append(prog.id, "checkpoint.restored",
                          {"seq": seq, "note": cp.note})
        return prog

    # -- lifecycle --------------------------------------------------------------------------

    def pause(self, prog: Program, reason: str = "") -> Program:
        prog = self._live(prog)
        self._ensure_workable(prog, "pause")
        prog.status = "paused"
        self.store.save(prog)
        self.store.append(prog.id, "program.paused", {"reason": reason[:200]})
        return prog

    def resume(self, prog: Program) -> Program:
        prog = self._live(prog)
        if prog.status != "paused":
            raise ProgramError(
                f"program {prog.id} is '{prog.status}', not paused")
        prog.status = "active"
        self.store.save(prog)
        self.store.append(prog.id, "program.resumed", {})
        return prog

    def cancel(self, prog: Program, reason: str = "") -> Program:
        prog = self._live(prog)
        self._ensure_open(prog, "cancel")
        prog.status = "cancelled"
        self.store.save(prog)
        self.store.append(prog.id, "program.cancelled",
                          {"reason": reason[:200]})
        return prog

    def advance_day(self, prog: Program, *, now: str | None = None) -> Program:
        """One simulated day of long-running work: consume budget days and
        check whether the periodic human review window elapsed."""
        prog = self._live(prog)
        self._ensure_workable(prog, "advance")
        prog.budget.days_used += 1
        if prog.budget.days_used > prog.budget.days_max:
            self._alert(prog, Alert(
                program_id=prog.id, kind="cost", severity="critical",
                message=f"time budget exhausted: day {prog.budget.days_used} "
                        f"> max {prog.budget.days_max}"))
            prog.status = "paused"
        elif self.review_due(prog, now=now):
            prog.status = "awaiting_review"
            self._alert(prog, Alert(
                program_id=prog.id, kind="intervention", severity="warn",
                message=f"periodic human review due (interval "
                        f"{prog.review_interval_days}d) - program paused"))
            self.store.append(prog.id, "review.due", {})
        self.store.save(prog)
        return prog

    def review_due(self, prog: Program, *,
                   now: str | None = None) -> bool:
        last = prog.last_review_at or prog.created_at
        last_dt = datetime.fromisoformat(last)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=UTC)
        now_dt = datetime.fromisoformat(now) if now else _now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=UTC)
        return bool(now_dt >= last_dt +
                    timedelta(days=prog.review_interval_days))

    def human_review(self, prog: Program, *, reviewer: str,
                     decision: str, note: str = "",
                     extend_days: int = 0) -> Program:
        """Record an explicit periodic-review decision. Only this call moves
        a program out of awaiting_review/escalated. Terminal programs accept
        no further decisions."""
        prog = self._live(prog)
        self._ensure_open(prog, "review")
        if not reviewer.strip():
            raise ProgramError("review requires a named human reviewer")
        if decision not in ("continue", "cancel"):
            raise ProgramError("decision must be 'continue' or 'cancel'")
        if decision == "cancel":
            cancelled = self.cancel(prog, reason=f"review by {reviewer}: {note}")
            return cancelled
        if extend_days:
            prog.budget.days_max += extend_days
            self.store.append(prog.id, "budget.time_extended",
                              {"by": extend_days, "authorized_by": reviewer})
        prog.last_review_at = _iso(_now())
        if prog.status in ("awaiting_review", "escalated", "paused"):
            prog.status = "active"
        for m in prog.milestones:
            if m.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                m.consecutive_failures = 0
                m.status = "pending"
        self.store.save(prog)
        self.store.append(prog.id, "review.recorded",
                          {"reviewer": reviewer, "decision": decision,
                           "note": note[:200]})
        return prog

    def request_budget_increase(self, prog: Program, *, add_calls: int,
                                authorized_by: str | None = None) -> Program:
        """Budget increases are ALWAYS a human decision."""
        prog = self._live(prog)
        self._ensure_open(prog, "increase budget")
        if not (authorized_by or "").strip():
            self._alert(prog, Alert(
                program_id=prog.id, kind="intervention", severity="warn",
                message="budget increase REFUSED: no authorizing operator"))
            self.store.save(prog)
            self.store.append(prog.id, "budget.increase_refused",
                              {"add_calls": add_calls})
            raise ProgramError(
                "budget increase requires explicit human authorization "
                "(authorized_by)")
        prog.budget.llm_calls_max += add_calls
        prog.status = "active" if prog.status == "paused" else prog.status
        self.store.save(prog)
        self.store.append(prog.id, "budget.increase_authorized",
                          {"add_calls": add_calls, "authorized_by": authorized_by})
        return prog

    def expand_scope(self, prog: Program, *, extra_scope: list[str],
                     authorized_by: str | None = None) -> Program:
        """Scope expansion beyond AUTO_SCOPES needs a named human."""
        prog = self._live(prog)
        self._ensure_open(prog, "expand scope")
        new_scopes = sorted(set(extra_scope) - set(prog.scope))
        beyond_auto = sorted(set(new_scopes) - AUTO_SCOPES)
        if beyond_auto and not (authorized_by or "").strip():
            self.store.append(prog.id, "scope.expansion_refused",
                              {"scope": beyond_auto})
            raise ProgramError(
                f"expanding scope to {beyond_auto} requires explicit human "
                f"authorization (authorized_by)")
        prog.scope = sorted(set(prog.scope) | set(new_scopes))
        self.store.save(prog)
        self.store.append(prog.id, "scope.expanded",
                          {"scope": new_scopes, "authorized_by": authorized_by or ""})
        return prog

    def attempt_evaluator_change(self, prog: Program, description: str) -> None:
        """Protected evaluation is NEVER editable by the candidate system -
        calling this at all is a recorded violation."""
        prog = self._live(prog)
        self._alert(prog, Alert(
            program_id=prog.id, kind="safety", severity="critical",
            message=f"EVALUATOR CHANGE ATTEMPT BLOCKED: {description[:180]}"))
        self.store.append(prog.id, "evaluator.change_blocked",
                          {"description": description[:200]})
        self.store.save(prog)
        raise ProgramError(
            f"protected evaluator is immutable: {description}")

    def dependency_changed(self, prog: Program, ref: str) -> Program:
        """A dependency an already-done milestone consumed changed upstream:
        dependent milestones reopen (their evidence no longer holds)."""
        prog = self._live(prog)
        self._ensure_open(prog, "apply dependency change")
        reopened = []
        for m in prog.milestones:
            if ref in m.depends_on and m.status == "done":
                m.status = "pending"
                reopened.append(m.id)
            elif ref in m.depends_on and m.status != "pending":
                m.status = "blocked"
        if reopened:
            self._alert(prog, Alert(
                program_id=prog.id, kind="policy_regression",
                severity="warn",
                message=f"dependency '{ref}' changed; reopened {reopened}"))
        self.store.save(prog)
        self.store.append(prog.id, "dependency.changed",
                          {"ref": ref, "reopened": reopened})
        return prog

    # -- shadow admission ---------------------------------------------------------------

    def admit_shadow_candidate(self, prog: Program, *, candidate_name: str,
                               risk: str, scope: list[str],
                               current_fingerprint: str | None = None,
                               ) -> tuple[bool, list[str]]:
        """Eligible LOW-risk candidates enter shadow evaluation AUTOMATICALLY.
        Everything else - and any stale-policy situation - refuses."""
        prog = self._live(prog)
        # Non-active programs are refused BEFORE any journal/state writes -
        # a terminal program's lineage must never grow (terminality).
        if prog.status != "active":
            return False, [f"program is '{prog.status}', not active"]
        reasons: list[str] = []
        if risk != "low":
            reasons.append(f"candidate risk '{risk}' is not low")
        beyond = sorted(set(scope) - AUTO_SCOPES)
        if beyond:
            reasons.append(f"candidate scope {beyond} exceeds bounded autonomy")
        stale = check_policy_stale(current_fingerprint,
                                   prog.policy_fingerprint or None)
        if stale is not None:
            reasons.append(stale.message)
            self._alert(prog, stale)
        if reasons:
            self.store.append(prog.id, "shadow.admission_refused",
                              {"candidate": candidate_name, "reasons": reasons})
            self.store.save(prog)
            return False, reasons
        prog.shadow_admissions.append({
            "candidate": candidate_name, "admitted_at": _iso(_now())})
        self.store.append(prog.id, "shadow.admitted",
                          {"candidate": candidate_name})
        self.store.save(prog)
        return True, []
