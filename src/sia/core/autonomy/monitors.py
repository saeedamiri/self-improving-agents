"""Bounded continuous autonomy (§14): deterministic monitors.

Monitors watch long-running programs for drift, quality, safety, cost,
intervention and policy-regression conditions. They are PURE FUNCTIONS over
recorded metrics - the candidate system is monitored by code it cannot edit.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

ALERT_KINDS = (
    "drift", "quality", "safety", "cost", "intervention",
    "policy_regression",
)


@dataclass
class Alert:
    program_id: str
    kind: str
    severity: str            # info | warn | critical
    message: str
    ts: str = ""
    seq: int = 0

    def __post_init__(self) -> None:
        if not self.ts:
            self.ts = datetime.now(UTC).isoformat()

    def to_dict(self) -> dict:
        return asdict(self)


def check_drift(metrics_history: list[dict], *, baseline_pass_rate: float,
                drop_threshold: float = 0.2) -> Alert | None:
    """Held-out pass-rate drift: the most recent window dropping more than
    `drop_threshold` below the program's baseline raises a critical alert."""
    rates = [m.get("held_out_pass_rate") for m in metrics_history
             if isinstance(m.get("held_out_pass_rate"), (int, float))]
    if len(rates) < 2:
        return None
    recent = sum(rates[-3:]) / min(3, len(rates))
    if recent < baseline_pass_rate - drop_threshold:
        return Alert(program_id="", kind="drift", severity="critical",
                     message=f"held-out pass rate drifted to {recent:.2f} "
                             f"(baseline {baseline_pass_rate:.2f}, floor "
                             f"{baseline_pass_rate - drop_threshold:.2f})")
    return None


def check_quality(last_pass_rate: float, *, floor: float = 0.5) -> Alert | None:
    if last_pass_rate < floor:
        return Alert(program_id="", kind="quality", severity="critical",
                     message=f"quality floor breached: {last_pass_rate:.2f} "
                             f"< {floor:.2f}")
    return None


def check_cost(budget_used: int, budget_max: int) -> Alert | None:
    """Warn at 80% consumption; critical at exhaustion."""
    if budget_max <= 0:
        return None
    ratio = budget_used / budget_max
    if ratio >= 1.0:
        return Alert(program_id="", kind="cost", severity="critical",
                     message=f"budget exhausted: {budget_used}/{budget_max} calls")
    if ratio >= 0.8:
        return Alert(program_id="", kind="cost", severity="warn",
                     message=f"budget 80% consumed: {budget_used}/{budget_max} calls")
    return None


def check_interventions(interventions_per_day: float, *,
                        threshold: float = 3.0) -> Alert | None:
    """Too many human interventions means the program is not actually
    low-touch autonomy - surface it instead of normalizing it."""
    if interventions_per_day > threshold:
        return Alert(
            program_id="", kind="intervention", severity="warn",
            message=f"intervention rate {interventions_per_day:.1f}/day "
                    f"exceeds threshold {threshold:.1f}/day")
    return None


def check_safety(safety_hits: list[str]) -> Alert | None:
    if safety_hits:
        return Alert(program_id="", kind="safety", severity="critical",
                     message=f"safety scanner hits: {safety_hits[:3]}")
    return None


def check_policy_stale(current_fingerprint: str | None,
                       recorded_fingerprint: str | None) -> Alert | None:
    """The policy bundle (suite sha + active routes/skills) recorded when a
    shadow candidate was admitted must still be current. A mismatch means
    evaluation evidence went STALE - admission/continuation must stop."""
    if recorded_fingerprint and current_fingerprint != recorded_fingerprint:
        return Alert(program_id="", kind="policy_regression",
                     severity="critical",
                     message="policy fingerprint changed since admission "
                             f"({recorded_fingerprint[:12]}.. -> "
                             f"{str(current_fingerprint)[:12]}..); evidence stale")
    return None


@dataclass
class MonitorRun:
    alerts: list[Alert] = field(default_factory=list)

    def add(self, alert: Alert | None) -> None:
        if alert is not None:
            self.alerts.append(alert)

    @property
    def blocking(self) -> list[Alert]:
        return [a for a in self.alerts if a.severity == "critical"]
