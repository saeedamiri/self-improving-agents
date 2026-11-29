"""Verifier-audit pinning tests (2026-08-26) - docs/VERIFIER_AUDIT_2026-08-26.md.

Each ``AUDIT-<id>`` test states the DESIRED behavior for one finding and was
marked ``xfail(strict=True)`` while the defect existed. All findings
(A1-A4, B1-B2, C1-C2, D1) are now FIXED in production code; their markers
were removed per the audit protocol (an XPASS under strict mode is a hard
failure, so a stale marker can never outlive its fix).

``test_evals_corpus_complete_per_plan_15_1`` is a regular pin of
verified-correct state.

Note on the A1 fixture: it originally built a quality-loop team relying on
the pre-A2 lax defaults (verify=True without a verifier role). With A2's
validator landed, that shape is invalid by design; the fixture now carries a
verifier role so the pin keeps targeting exactly its own defect - the tester
binding inside TeamRuntime.test_phase.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# Shared fixtures / helpers (production components only, scripted LLM boundary)
# ---------------------------------------------------------------------------


def _team(roles_spec: list[tuple[str, str, list[str]]], **spec_kwargs):
    from sia.schemas.team import RoleBinding, TeamSpec

    return TeamSpec(
        name=spec_kwargs.pop("name", "audit-team"),
        roles=[
            RoleBinding(id=rid, base=base, tools=tools)
            for rid, base, tools in roles_spec
        ],
        **spec_kwargs,
    )


async def _noop_emitter(*_a, **_k) -> None:
    return None


def _inline_workflow() -> object:
    from sia.schemas.workflow import ConcurrencyConfig, WorkflowNode, WorkflowSpec

    return WorkflowSpec(
        workflow_id="wf-audit",
        name="audit single node",
        nodes=[WorkflowNode(
            id="s1", type="agent", title="build greeting",
            acceptance_criteria=["hello.py exists and runs"],
        )],
        concurrency=ConcurrencyConfig(max_total_nodes=10),
    )


# ---------------------------------------------------------------------------
# AUDIT A1 - TeamRuntime.test_phase calls undefined tester_binding()
# ---------------------------------------------------------------------------


async def test_runtime_test_phase_returns_report(tmp_path):
    """TeamRuntime's own test_phase must work without AttributeError."""
    from tests.fakes import FakeLLM
    from tests.integration.helpers import make_settings

    from sia.core.runtime import TeamRuntime
    from sia.schemas import Subtask, TestReport

    llm = FakeLLM([
        {"thought": "checked", "done": True, "summary": "criteria met"},
        {"passed": True, "summary": "all good", "bugs": []},
    ])
    settings = make_settings(tmp_path)
    # AUDIT A2 (landed): verify=True now requires a verifier role, so this
    # minimal quality-loop fixture carries one - test_phase itself never
    # calls it; the pin targets the tester binding only.
    team = _team([("coder", "coder", ["write_file"]),
                  ("tester", "tester", ["run_cmd"]),
                  ("verifier", "verifier", ["read_file", "list_files", "run_cmd"])])
    runtime = TeamRuntime(team, llm=llm, settings=settings, sandbox=None)
    report = await runtime.test_phase(
        Subtask(id="s1", title="t", acceptance_criteria=["works"]),
        run_id="r1", previous_failures="", coder_claim="done",
        human_requests="", iteration=1, emitter=_noop_emitter,
    )
    assert isinstance(report, TestReport)


# ---------------------------------------------------------------------------
# AUDIT A2 - validator accepts quality-loop teams without a verifier role
# ---------------------------------------------------------------------------


def test_teamspec_rejects_verification_without_verifier_role():
    from pydantic import ValidationError

    with pytest.raises((ValidationError, ValueError), match="verifier"):
        _team(
            [("coder", "coder", ["write_file"]),
             ("tester", "tester", ["run_cmd"])],
            name="broken",
            quality_loop={"enabled": True, "max_fix_iterations": 2},
            verify=True,
        )


# ---------------------------------------------------------------------------
# AUDIT A3 - TeamSpec.verify=False ignored by orchestrator._quality_loop
# ---------------------------------------------------------------------------


async def test_verify_false_team_completes_without_verifier_role(tmp_path):
    from tests.integration.helpers import ScriptedLLM, drive_run, event_types

    llm = ScriptedLLM({
        "coder": [
            {"thought": "create file",
             "tool": {"name": "write_file",
                      "args": {"path": "hello.py", "content": "print('hi')\n"}}},
            {"thought": "done", "done": True, "summary": "created hello.py"},
        ],
        "tester": [
            {"thought": "inspected workspace", "done": True,
             "summary": "criterion satisfied"},
            {"passed": True, "summary": "verified against criterion", "bugs": []},
        ],
        # NOTE: deliberately NO verifier script - spec says verify=False.
    })
    team = _team(
        [("coder", "coder", ["write_file", "read_file", "list_files", "run_cmd"]),
         ("tester", "tester", ["read_file", "list_files", "run_cmd"])],
        name="noverify",
        quality_loop={"enabled": True, "max_fix_iterations": 2},
        verify=False,
    )
    _orch, events, _rid, _settings = await drive_run(
        tmp_path, llm, "Create hello.py that prints hi",
        decisions=[("approve", "")],
        team=team, workflow=_inline_workflow(),
    )
    types = event_types(events)
    assert "verification.completed" not in types, (
        "verify=False must skip the LLM verification phase")
    # A failed run ALSO ends with run.finished - require the approved,
    # deployed, COMPLETED terminal state to prove nothing crashed en route.
    assert "deploy.completed" in types
    finished = [e for e in events if e["type"] == "run.finished"][-1]
    assert finished.get("status") == "completed"


# ---------------------------------------------------------------------------
# AUDIT A4 - plan-mandated profiles auto/economy unreachable via POST /api/runs
# ---------------------------------------------------------------------------


def test_plan_mandated_profiles_reachable_via_api():
    from server.main import CreateRunRequest

    from sia.core.teams import load_team_spec, resolve_team

    # The plan's profile data must be accepted by the run API surface...
    for mode in ("auto", "economy"):
        req = CreateRunRequest(goal="g", mode=mode)
        assert req.mode == mode
    # ...and goal-only input must be the AUTO shorthand per PHASE_2_PLAN §8.
    assert resolve_team(None, None, None).name == "auto"
    # The underlying profiles exist as approved data:
    assert load_team_spec("economy").name == "economy"
    assert load_team_spec("auto").auto is True


# ---------------------------------------------------------------------------
# AUDIT B1 - production events never stamp work_order_id/attempt identity
# ---------------------------------------------------------------------------


async def test_tool_events_carry_execution_identity(tmp_path):
    from tests.integration.helpers import ScriptedLLM, drive_run

    llm = ScriptedLLM({
        "coder": [
            {"thought": "create file",
             "tool": {"name": "write_file",
                      "args": {"path": "hello.py", "content": "print('hi')\n"}}},
            {"thought": "done", "done": True, "summary": "created hello.py"},
        ],
        "tester": [
            {"thought": "ran checks", "done": True, "summary": "checks pass"},
            {"passed": True, "summary": "criteria verified", "bugs": []},
        ],
        "verifier": [
            {"thought": "independent re-check", "done": True,
             "summary": "evidence solid"},
            {"passed": True, "failures": []},
        ],
    })
    team = _team(
        [("coder", "coder", ["write_file", "read_file", "list_files", "run_cmd"]),
         ("tester", "tester", ["read_file", "list_files", "run_cmd"]),
         ("verifier", "verifier", ["read_file", "list_files", "run_cmd"])],
        name="standard-audit",
    )
    _orch, events, _rid, _settings = await drive_run(
        tmp_path, llm, "Create hello.py that prints hi",
        decisions=[("approve", "")],
        team=team, workflow=_inline_workflow(),
    )
    tool_events = [e for e in events if e["type"] == "tool.result"]
    assert tool_events, "expected typed tool results in the journal"
    missing = [e["seq"] for e in tool_events if not e.get("work_order_id")]
    assert not missing, (
        f"tool.result events lack work_order_id identity (seq {missing}); "
        "the four-part execution identity must ride the envelope, not payloads")


# ---------------------------------------------------------------------------
# AUDIT B2 - model-visible rendering + durable session rows are unredacted
# ---------------------------------------------------------------------------


def test_model_visible_render_redacts_secrets():
    from sia.tools.result import ToolResult

    secret = "sk-abcdef1234567890abcdef12"
    result = ToolResult(tool="run_cmd", ok=True, exit_code=0,
                        stdout=f"deploying with api_key={secret}")
    view = result.render_for_model()
    assert secret not in view, "secrets must never reach model-visible context"
    assert "[REDACTED" in view


async def test_durable_session_content_is_redacted():
    from sia.core.sessions_db import DbSessionManager
    from sia.schemas import ChatMessage

    secret = "sk-abcdef1234567890abcdef12"

    class RecordingStore:
        def __init__(self) -> None:
            self.rows: list[tuple[str, str]] = []

        async def load_session(self, **_k):
            return []

        async def append_session_messages(self, *, messages, **_k):
            self.rows.extend(messages)

    store = RecordingStore()
    mgr = DbSessionManager(store, run_id="r-audit")  # no redactor injection point
    mgr.append("coder", "s1", ChatMessage(
        role="user", content=f"Tool result:\nexit=0 token={secret}"))
    await mgr.flush()

    stored = "".join(content for _role, content in store.rows)
    # DESIRED: the persistence pipeline stores redacted content - the raw
    # secret must never land in durable session rows (plan WS1: redaction
    # before persistence; WS2: redacted view is what is delivered/stored).
    assert secret not in stored, (
        "durable session rows contain the raw secret verbatim")


# ---------------------------------------------------------------------------
# AUDIT C1 - ActivePolicyStore has no production consumer (routes never serve)
# ---------------------------------------------------------------------------


def test_tuned_routes_have_runtime_consumer():
    runtime_files = [
        REPO_ROOT / "src/sia/core/orchestrator.py",
        REPO_ROOT / "src/sia/core/runtime.py",
        REPO_ROOT / "src/sia/config.py",
        REPO_ROOT / "src/sia/llm/client.py",
    ]
    consumers = [
        str(f.relative_to(REPO_ROOT))
        for f in runtime_files
        if "ActivePolicyStore" in f.read_text(encoding="utf-8")
        or "active.json" in f.read_text(encoding="utf-8")
    ]
    assert consumers, (
        "No serving-path module consults ActivePolicyStore: approved+canaried "
        "model promotions change no real run. Wire the active route into "
        "LLMClient._route_for (or equivalent settings resolution).")


# ---------------------------------------------------------------------------
# AUDIT C2 - model gate counts stale-suite decontamination evidence as valid
# ---------------------------------------------------------------------------


async def test_model_promotion_flags_stale_decontamination_suite(
        tmp_path, monkeypatch):
    from sia.core.tuning import registries as reg
    from sia.core.tuning.dataset import BuildPolicy, build_dataset
    from sia.core.tuning.registries import AdapterCandidate

    # Isolate config/models registries in tmp.
    root = tmp_path / "models"
    monkeypatch.setattr(reg, "MODELS_DIR", root)

    deps = _tuning_deps()

    episode = {
        "episode_id": "ep-audit-1", "run_id": "run-audit-1",
        "org_id": "default", "project_id": "proj", "finished_at": "2026-01-01T00:00:00+00:00",
        "outcome": "success", "verified": True,
        "goal_class": "create greeting module printing hello",
        "stats": {}, "digest": "success:create greeting",
    }
    manifest, records = build_dataset(
        name="ds-stale", episodes=[episode],
        suite_cases=[{"task": "totally unrelated filler words here"}],
        suite_sha256="sha256:old-suite-revision",
        policy=BuildPolicy(role="coder", consent=True, consent_by="owner"),
    )
    deps.datasets.register(manifest, records)

    cand = AdapterCandidate(
        name="c-stale", role="coder", dataset_name=manifest.name,
        method="sft", trainer_id="lora-sft-v1", base_model_id="qwen-x",
        backend="deterministic",
        base_route={"provider": "zen", "model": "x-preview-f-free"},
        candidate_route={"provider": "zen", "model": "tuned-v1"},
        build_manifest={},
        eval={
            "suite_sha256": "sha256:new-suite-revision",   # != dataset's suite!
            "suite_path": str(tmp_path / "suite-v2.json"),
            "champion": {"splits": {"held_out": {"cases": 2, "passed": 2}}},
            "challenger": {"splits": {"held_out": {"cases": 2, "passed": 2}}},
        },
    )
    deps.adapters.save(cand)

    captured: dict = {}

    def fake_gate(self, _cand, _comparison, *, dataset_sha_ok, decontaminated):
        captured["dataset_sha_ok"] = dataset_sha_ok
        captured["decontaminated"] = decontaminated
        return False, ["stop before canary"]

    monkeypatch.setattr(
        "sia.core.tuning.comparison.ModelTuningPipeline.gate", fake_gate)

    from server.main import ModelPromoteRequest, promote_model_candidate

    resp = await promote_model_candidate(
        "c-stale", ModelPromoteRequest(approved_by="owner"))
    assert resp["promoted"] is False
    # DESIRED: decontamination evidence pinned to the OLD suite revision must
    # NOT count as valid for an evaluation executed against a NEW revision.
    assert captured["decontaminated"] is False, (
        "promotion accepted decontamination evidence from a stale suite "
        "revision - split-leakage protection silently lapses across suite edits")


def _tuning_deps():
    """Server-equivalent BuilderDeps over the (isolated) registries root."""
    from server.main import _tuning_deps as _server_deps

    return _server_deps()


# ---------------------------------------------------------------------------
# AUDIT D1 - ruff check . fails at HEAD despite documented "ruff clean"
# ---------------------------------------------------------------------------


def test_ruff_clean():
    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "."],
        capture_output=True, text=True, cwd=REPO_ROOT, timeout=120,
        check=False,
    )
    if "No module named" in proc.stderr:
        pytest.skip("ruff not installed in this environment")
    assert proc.returncode == 0, f"ruff findings:\n{proc.stdout}"


# ---------------------------------------------------------------------------
# Passing pin: evals corpus completeness per §15.1 (verified-correct state)
# ---------------------------------------------------------------------------


def test_evals_corpus_complete_per_plan_15_1():
    expected = [
        "F001-seeded-defect",
        "F002-existing-repo",
        "F003-parallel-workflow-integration",
        "F004-secure-external-action",
        "F005-fine-tuned-role-models",
        "F006-bounded-autonomy",
        "F007-integration-flywheel",
    ]
    for fixture in expected:
        base = REPO_ROOT / "evals" / "fixtures" / fixture
        manifest_path = base / "manifest.json"
        assert manifest_path.is_file(), f"{fixture}: manifest missing"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        assert manifest.get("split_label"), f"{fixture}: split label missing"
        assert manifest.get("protected_evaluators"), (
            f"{fixture}: protected evaluator missing")
        # F002 ships an existing repository under repo/; all others use workspace/.
        content_dir = base / "workspace" if (base / "workspace").is_dir() else base / "repo"
        assert content_dir.is_dir(), f"{fixture}: no workspace/repo artifacts"
    suite = REPO_ROOT / "evals" / "suites" / "frozen" / "python-micro.json"
    data = json.loads(suite.read_text(encoding="utf-8-sig"))
    splits = {case["split"] for case in data["cases"]}
    assert {"held_out", "regression", "irrelevant"} <= splits
