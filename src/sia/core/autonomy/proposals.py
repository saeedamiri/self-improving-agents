"""Bounded continuous autonomy (PHASE_2_PLAN.md §14): proposal mining.

Proposals are maintenance / research / improvement tasks derived
DETERMINISTICALLY from durable evidence - never model judgment:

- failure clusters (mined episode taxonomy, see core.episodes);
- stale components (files/registries not touched within a window);
- operational signals (canary flaps, repeated escalations, drift);
- approved organizational goals.

Every proposal carries an expected value, confidence, cost estimate, risk
class and explicit scope. Eligibility and prioritization are pure functions
so the candidate system cannot talk itself into a bigger mandate: authority,
budgets, protected evaluation, deployment and high-impact promotion stay
outside candidate control.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

KINDS = ("maintenance", "research", "improvement")
SOURCES = ("failure_cluster", "stale_component", "operational_signal", "org_goal")
RISKS = ("low", "medium", "high")

# Scopes a LOW-risk proposal may touch without any human authorization.
# Anything else (production code paths, connectors, deploy targets, the
# evaluator itself) is outside candidate control by construction.
AUTO_SCOPES = frozenset({"skills", "docs", "tests", "runbook"})

# Deterministic eligibility caps (documented floors, config-data not vibes).
MAX_AUTO_COST_CALLS = 40
MAX_CONSECUTIVE_FAILURES = 3


@dataclass
class Proposal:
    kind: str                    # maintenance | research | improvement
    source: str                  # failure_cluster | stale_component | ...
    title: str
    detail: str = ""
    risk: str = "low"
    expected_value: float = 1.0  # 1..5, deterministic from evidence size
    confidence: float = 0.5      # 0..1, evidence-backed share
    cost_estimate_calls: int = 10
    scope: list[str] = field(default_factory=lambda: ["docs"])
    dependencies: list[str] = field(default_factory=list)
    external_refs: dict[str, str] = field(default_factory=dict)
    source_refs: list[str] = field(default_factory=list)
    id: str = ""
    status: str = "proposed"     # proposed|eligible|ineligible|duplicate|rejected
    reasons: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.id:
            self.id = f"prop-{uuid.uuid4().hex[:10]}"

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> Proposal:
        d = {k: v for k, v in d.items() if k in Proposal.__dataclass_fields__}
        return Proposal(**d)


def _tokens(text: str) -> set[str]:
    return {w for w in "".join(c.lower() if c.isalnum() else " "
                               for c in text).split() if len(w) > 2}


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


DEDUP_THRESHOLD = 0.6


def dedupe_proposals(proposals: list[Proposal],
                     *, existing: list[Proposal] | None = None) -> list[Proposal]:
    """Deterministic deduplication: near-identical titles/details collapse
    onto the highest-priority member; proposals duplicating something in
    `existing` (already known/rejected) are marked duplicate outright."""
    def score(p: Proposal) -> float:
        return prioritize([p])[0][0]

    kept: list[Proposal] = []
    for p in sorted(proposals, key=score, reverse=True):
        twin = next((q for q in kept
                     if q.kind == p.kind
                     and similarity(q.title + " " + q.detail,
                                    p.title + " " + p.detail) >= DEDUP_THRESHOLD),
                    None)
        if twin is not None:
            twin.source_refs = sorted(set(twin.source_refs + p.source_refs))
            p.status = "duplicate"
            p.reasons = [f"duplicate of {twin.id}"]
            continue
        prior = next((q for q in (existing or [])
                      if similarity(q.title + " " + q.detail,
                                    p.title + " " + p.detail) >= DEDUP_THRESHOLD),
                     None)
        if prior is not None:
            p.status = "duplicate"
            p.reasons = [f"duplicates known proposal {prior.id}"]
            continue
        kept.append(p)
    return kept


def check_eligible(p: Proposal) -> tuple[bool, list[str]]:
    """Deterministic eligibility rules (§14). Never consults a model."""
    reasons: list[str] = []
    if p.risk != "low":
        reasons.append(
            f"risk class '{p.risk}' requires human authorization before any "
            f"program may start (low-risk only under bounded autonomy)")
    out_of_scope = sorted(set(p.scope) - AUTO_SCOPES)
    if out_of_scope:
        reasons.append(
            f"scope {out_of_scope} is outside candidate control "
            f"(auto scopes: {sorted(AUTO_SCOPES)})")
    if p.cost_estimate_calls > MAX_AUTO_COST_CALLS:
        reasons.append(
            f"cost estimate {p.cost_estimate_calls} calls exceeds the "
            f"auto-start cap ({MAX_AUTO_COST_CALLS})")
    unmet = [d for d in p.dependencies if d.startswith("proposal:")]
    if unmet:
        reasons.append(f"unresolved proposal dependencies: {unmet}")
    return (not reasons), reasons


def priority_score(p: Proposal) -> float:
    """expected value * confidence, discounted by risk and cost."""
    risk_penalty = {"low": 0.0, "medium": 1.0, "high": 3.0}[p.risk]
    return round(p.expected_value * p.confidence
                 - risk_penalty - p.cost_estimate_calls / 100.0, 4)


def prioritize(proposals: list[Proposal]) -> list[tuple[float, Proposal]]:
    """Stable deterministic ordering: score desc, then id for ties."""
    return sorted(((priority_score(p), p) for p in proposals),
                  key=lambda t: (-t[0], t[1].id))


def _now() -> str:
    return datetime.now(UTC).isoformat()


def mine_proposals(
    *,
    clusters: list[dict] | None = None,
    episodes: list[dict] | None = None,
    stale_components: list[dict] | None = None,
    signals: list[dict] | None = None,
    org_goals: list[dict] | None = None,
) -> list[Proposal]:
    """Mine proposals from the four §14 sources. All inputs are plain data;
    output ordering is deterministic (see prioritize)."""
    out: list[Proposal] = []

    verified_ids = {e["episode_id"] for e in (episodes or [])
                    if e.get("verified")}
    for c in sorted(clusters or [], key=lambda x: x.get("goal_class", "")):
        size = int(c.get("size") or len(c.get("episode_ids", [])) or 1)
        refs = list(c.get("episode_ids", []))
        proof = [r for r in refs if r in verified_ids]
        out.append(Proposal(
            kind="improvement",
            source="failure_cluster",
            title=f"fix recurring {c.get('cause', 'worker')} failures: "
                  f"{str(c.get('goal_class', ''))[:48]}",
            detail=f"cluster of {size} failed episode(s); mined cause "
                   f"'{c.get('cause')}' with tolerant task grouping",
            risk="low",
            expected_value=min(5.0, 1.0 + size),
            confidence=(len(proof) / max(1, len(refs))) if refs else 0.3,
            cost_estimate_calls=min(MAX_AUTO_COST_CALLS, 8 + 2 * size),
            scope=["skills"],
            source_refs=refs))

    for comp in sorted(stale_components or [],
                       key=lambda x: str(x.get("name", ""))):
        days = int(comp.get("age_days", 999))
        out.append(Proposal(
            kind="maintenance",
            source="stale_component",
            title=f"refresh stale component '{comp.get('name', '?')}'",
            detail=str(comp.get("note", "not touched within the review window")),
            risk="low",
            expected_value=min(4.0, 1.0 + days / 30.0),
            confidence=0.7,
            cost_estimate_calls=12,
            scope=["docs", "runbook"] if comp.get("doc_only", True)
            else ["skills"],
            source_refs=[str(comp.get("name", ""))]))

    for sig in sorted(signals or [], key=lambda x: str(x.get("signal", ""))):
        sev = str(sig.get("severity", "low"))
        out.append(Proposal(
            kind="research",
            source="operational_signal",
            title=f"investigate operational signal '{sig.get('signal', '?')}'",
            detail=str(sig.get("detail", "")),
            risk="low" if sev == "low" else "medium",
            expected_value=3.0 if sev == "low" else 4.0,
            confidence=0.6,
            cost_estimate_calls=15,
            scope=["docs", "tests"],
            source_refs=[str(sig.get("ref", sig.get("signal", "")))]))

    for goal in sorted(org_goals or [], key=lambda x: str(x.get("title", ""))):
        out.append(Proposal(
            kind=str(goal.get("kind", "improvement")),
            source="org_goal",
            title=str(goal.get("title", "approved organizational goal")),
            detail=str(goal.get("detail", "")),
            risk="medium",   # org goals widen scope -> need human sign-off
            expected_value=float(goal.get("value", 3.0)),
            confidence=0.8,
            cost_estimate_calls=int(goal.get("cost_calls", 20)),
            scope=list(goal.get("scope", ["docs"])),
            source_refs=[str(goal.get("org", "default"))]))

    ok_map = {}
    for _, p in prioritize(out):
        ok, reasons = check_eligible(p)
        p.status = "eligible" if ok else "ineligible"
        p.reasons = reasons
        p.external_refs["mined_at"] = _now()
        ok_map[p.id] = ok
    return out
