"""Zwriter review tests — Phase 2 Stage 1 spec compliance (docs/PHASE_2_PLAN.md §6).

The builder marked Stage 1 COMPLETE / exit gate MET, but the following spec
requirements are not implemented. These tests are expected to FAIL until each
capability lands; flip them to passing (and keep them) when implementing:

  1. per-role model routes + constrained fallback        (spec lines ~298-308)
  2. provider failure taxonomy incl. Retry-After         (spec lines ~302-304)
  3. protected-evaluator write guard on tools            (spec lines ~275-279, ~335)
  4. envelope identity/redaction-class fields            (spec lines ~250-253)

Do not delete these tests to make the suite green — implement the behavior.
"""

from __future__ import annotations

import inspect


def test_role_model_routes_with_fallback_budgets_exist() -> None:
    """Spec WS3: 'Add a minimal vendor-neutral model route for each role: ordered
    eligible models, capability requirements, request deadline, retry budget,
    fallback budget, and maximum total elapsed time.' A single fixed model per
    role does not satisfy this; route resolution and fallback events must exist."""
    from sia.llm import client

    assert hasattr(client, "ModelRoute"), (
        "sia.llm.client.ModelRoute missing: roles map to exactly one model with "
        "no ordered fallback route, deadlines, or fallback budgets "
        "(PHASE_2_PLAN.md §6 WS3)"
    )


def test_provider_failure_taxonomy_and_retry_after_exist() -> None:
    """Spec WS3: 'Honor provider Retry-After ... Classify rate limit, timeout,
    connection, provider-internal, authentication, invalid-request, context-limit,
    and structured-output failures rather than retrying all failures alike.'"""
    from sia.llm import client

    assert hasattr(client, "classify_provider_error") and hasattr(
        client, "ErrorClass"
    ), (
        "provider failure taxonomy missing: retries currently branch on raw openai "
        "exception types with no classified error classes and no Retry-After "
        "capture (PHASE_2_PLAN.md §6 WS3)"
    )


def test_tool_executor_enforces_protected_evaluator_paths() -> None:
    """Spec WS5: 'Prevent workers from modifying protected evaluators.' The tool
    layer must accept a protected-path grant and return a denial ToolResult when a
    worker targets those paths; today nothing stops overwriting fixture tests."""
    from sia.tools import ToolExecutor

    params = inspect.signature(ToolExecutor.__init__).parameters
    assert "protected_paths" in params, (
        "ToolExecutor has no protected_paths grant: workers can overwrite "
        "protected evaluators/acceptance checks in the workspace "
        "(PHASE_2_PLAN.md §6 WS5)"
    )


def test_event_envelope_carries_identity_and_redaction_fields() -> None:
    """Spec WS1: every event carries organization/run/task/work-order/attempt
    identifiers, policy bundle reference, and redaction class as first-class
    envelope fields — not ad-hoc payload keys."""
    from sia.core.events import EventLog

    kwargs = inspect.signature(EventLog.emit).parameters
    missing = [
        name
        for name in ("work_order_id", "attempt_id", "policy_bundle", "redaction_class")
        if name not in kwargs
    ]
    assert not missing, (
        f"EventLog.emit lacks envelope fields {missing}: events are run-scoped "
        "only and redaction is unclassified (PHASE_2_PLAN.md §6 WS1)"
    )
