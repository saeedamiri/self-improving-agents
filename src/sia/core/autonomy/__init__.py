"""Bounded continuous autonomy (PHASE_2_PLAN.md §14).

Long-running, low-risk autonomous work under deterministic governance:
proposals mined from durable evidence, programs with budgets/checkpoints/
reviews/escalation, tamper-evident lineage, and monitors the candidate
system cannot edit. Authority stays with humans.
"""

from sia.core.autonomy.monitors import (  # noqa: F401
    Alert,
    check_cost,
    check_drift,
    check_interventions,
    check_policy_stale,
    check_quality,
    check_safety,
)
from sia.core.autonomy.programs import (  # noqa: F401
    AUTONOMY_DIR,
    AutonomyGovernor,
    Budget,
    BudgetExhausted,
    Checkpoint,
    Milestone,
    Program,
    ProgramClosed,
    ProgramError,
    ProgramStore,
)
from sia.core.autonomy.proposals import (  # noqa: F401
    AUTO_SCOPES,
    MAX_AUTO_COST_CALLS,
    Proposal,
    check_eligible,
    dedupe_proposals,
    mine_proposals,
    prioritize,
    priority_score,
)
