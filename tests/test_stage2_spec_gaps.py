"""Zwriter review tests — Phase 2 Stage 2 spec compliance (docs/PHASE_2_PLAN.md §7).

These tests encode Stage 2 deliverables that are NOT yet implemented. Per the
verification review of 2026-08-22 they are expected to FAIL; each one should be
flipped to passing (and kept) when the corresponding capability lands:

  1. bounded recovery packet on worker replacement   (spec lines ~441-442)
  2. bounded context compiler                        (spec lines ~444-445)
  3. idempotent tool replay via tool-request IDs     (spec lines ~435-436)

Do not delete these tests to make the suite green — implement the behavior.
"""

from __future__ import annotations

import importlib.util


def test_replacement_attempt_gets_bounded_recovery_packet_not_full_history() -> None:
    """Spec: 'Revoke the old lease ... Give a replacement a bounded recovery packet,
    not unlimited chat history.' The session manager must expose a packet builder
    that returns a capped summary (work order + latest evidence + attempted
    approaches), independent of how large the persisted session grew."""
    from sia.core.sessions_db import DbSessionManager

    assert hasattr(DbSessionManager, "build_recovery_packet"), (
        "DbSessionManager.build_recovery_packet missing: crash/stall replacement "
        "currently replays the full stored session via preload() instead of a "
        "bounded recovery packet (PHASE_2_PLAN.md §7)"
    )


def test_bounded_context_compiler_module_exists() -> None:
    """Spec: 'Introduce a bounded context compiler using goal, work order, relevant
    repository slices, dependency artifacts, approved skills, and current evidence.'
    Model context must come from a compiled, size-capped package rather than raw
    session replay."""
    assert importlib.util.find_spec("sia.core.context") is not None, (
        "sia.core.context (bounded context compiler) missing: model context is "
        "still assembled from unbounded session history (PHASE_2_PLAN.md §7)"
    )


def test_tool_request_ids_are_idempotent_on_recovery(store_factory=None) -> None:
    """Spec: 'Add idempotent transitions and tool-request IDs so recovery cannot
    repeat external or filesystem side effects silently.' Recording a request_id
    is not enough: the store must expose a lookup so a replayed invocation with a
    known request_id returns the recorded result instead of executing again."""
    from sia.core.store import Store

    assert hasattr(Store, "find_invocation_by_request"), (
        "Store.find_invocation_by_request missing: tool-request ids are logged but "
        "never consulted, so a resumed run can silently duplicate side effects "
        "(PHASE_2_PLAN.md §7 exit gate: 'cannot duplicate a recorded side effect')"
    )
