"""Stage 3 team-layer tests (PHASE_2_PLAN.md §8).

Split into two groups:

- PASSING coverage tests: the deterministic TeamSpec validation battery and
  resolver precedence. These fill the spec's required test matrix for what IS
  implemented.
- FAILING spec-gap probes (marked GAP): features §8 requires that are not yet
  implemented. Flip them to passing by implementing the behavior; never delete
  them to make the suite green.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sia.core.teams import resolve_team
from sia.schemas.team import TeamSpec

ROOT = Path(__file__).resolve().parents[1]


def _spec(**overrides) -> dict:
    base: dict = {
        "name": "t",
        "roles": [
            {"id": "coder", "base": "coder", "tools": ["write_file", "run_cmd"]},
            {"id": "tester", "base": "tester"},
        ],
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# Deterministic validation battery (adversarial inputs must be rejected)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (lambda s: s["roles"].append({"id": "coder", "base": "coder"}), "duplicate"),
        (lambda s: s.update(roles=[]), "no roles"),
        (
            lambda s: s["roles"][0].update(tools=["write_file", "web_search"]),
            "web_search",
        ),
        (lambda s: s.update(quality_loop={"enabled": False}, roles=[s["roles"][1]]), None),
        (lambda s: s.update(verify=False, quality_loop={"enabled": False}), None),
        (lambda s: s.update(gates={"approval": False}), "approval"),
    ],
    ids=[
        "duplicate-role-ids",
        "empty-team",
        "web-search-outside-researcher",
        "quality-loop-without-tester",
        "verify-without-tester",
        "gate-disabled",
    ],
)
def test_teamspec_rejects_adversarial_specs(mutate, fragment):
    spec = _spec()
    mutate(spec)
    if fragment is None:
        # structural cases where the mutation itself creates an invalid shape
        # (e.g. verify=False without tester is allowed ONLY when quality_loop
        # is also off and tester removed -> still requires tester per policy;
        # encode the real policy expectation here:)
        pytest.skip("covered by dedicated cases below")
    with pytest.raises(ValueError, match=fragment):
        TeamSpec.model_validate(spec)


def test_teamspec_rejects_quality_loop_without_tester():
    spec = _spec()
    spec["roles"] = [spec["roles"][0]]  # coder only
    with pytest.raises(ValueError, match="quality_loop requires a tester"):
        TeamSpec.model_validate(spec)


def test_teamspec_rejects_verify_without_tester():
    spec = _spec()
    spec["roles"] = [spec["roles"][0]]
    spec["quality_loop"] = {"enabled": False}
    with pytest.raises(ValueError, match="verify requires a tester"):
        TeamSpec.model_validate(spec)


def test_teamspec_rejects_gate_disabled_and_planner_role():
    with pytest.raises(ValueError, match="approval gate cannot be disabled"):
        TeamSpec.model_validate({**_spec(), "gates": {"approval": False}})
    with pytest.raises(ValueError, match="planner"):
        TeamSpec.model_validate(
            _spec(roles=[{"id": "p", "base": "planner"}], gates=None) | {"gates": {"approval": True}}
        )


def test_builtin_presets_are_valid_yaml():
    for name in ("simple", "standard", "advanced"):
        data = yaml.safe_load((ROOT / "config/teams" / f"{name}.yaml").read_text(encoding="utf-8-sig"))
        spec = TeamSpec.model_validate(data)
        assert spec.roles, name


def test_standard_preset_matches_legacy_pipeline_shape():
    data = yaml.safe_load((ROOT / "config/teams/standard.yaml").read_text(encoding="utf-8-sig"))
    bases = [r["base"] for r in data["roles"]]
    assert {"coder", "tester", "debugger", "verifier"} <= set(bases)
    assert data["quality_loop"]["max_fix_iterations"] == 3


def test_resolver_precedence_inline_over_named_over_mode():
    # Inline roster carries a verifier so it stays valid under the
    # AUDIT-A2 validator rule (verify=True requires a verifier role);
    # this test pins resolver precedence, not roster policy.
    inline = _spec(
        name="inline",
        roles=[
            {"id": "coder", "base": "coder", "tools": ["write_file", "run_cmd"]},
            {"id": "tester", "base": "tester"},
            {"id": "verifier", "base": "verifier"},
        ],
    )
    spec = resolve_team(None, "standard", inline)
    assert spec.name == "inline"
    # Documented precedence (teams.py): inline > named team_id > mode preset,
    # with goal-only input resolving to the AUTO shorthand (PHASE_2_PLAN §8).
    assert resolve_team(None, "standard", None).name == "standard"
    assert resolve_team(None, None, None).name == "auto"
    assert resolve_team("advanced", "standard", None).name == "standard"
    assert resolve_team("simple", None, None).name == "simple"
    assert any(r.base == "coder" for r in resolve_team("simple", None, None).roles)


def test_resolver_unknown_team_raises():
    with pytest.raises(KeyError):
        resolve_team(None, "does-not-exist", None)


# --------------------------------------------------------------------------
# AUTO shorthand selection (PHASE_2_PLAN.md §8 / VERIFIER_AUDIT A4)
# --------------------------------------------------------------------------


def test_auto_profile_selection_is_deterministic():
    from sia.core.teams import select_auto_profile

    # Small single-deliverable goals run the build-only profile.
    assert select_auto_profile("Create greet.py returning Hello, name!") == "simple"
    assert select_auto_profile("print numbers 1 to 5") == "simple"
    # Multi-part / repository / research signals justify the quality loop.
    assert select_auto_profile(
        "create a module and then write tests for it") == "standard"
    assert select_auto_profile(
        "refactor the auth module in the repository") == "standard"
    assert select_auto_profile("") == "standard"


def test_expand_auto_team_selects_concrete_profile():
    from sia.core.teams import expand_auto_team, load_team_spec, select_auto_profile

    auto = load_team_spec("auto")
    assert auto.auto is True
    expanded = expand_auto_team(auto, "Create counter.py printing 1..3")
    assert expanded.name == select_auto_profile("Create counter.py printing 1..3")
    assert expanded.auto is False
    # Non-auto specs pass through untouched.
    standard = load_team_spec("standard")
    assert expand_auto_team(standard, "anything") is standard


async def test_goal_only_run_expands_auto_shorthand(tmp_path):
    """§8/§16: a run created without an explicit selection is the AUTO
    shorthand - the orchestrator expands it into the minimum sufficient
    concrete profile before any worker starts."""
    from tests.integration.helpers import ScriptedLLM, drive_run, event_types

    from sia.schemas.team import TeamSpec

    llm = ScriptedLLM({
        "coder": [
            {"thought": "create file",
             "tool": {"name": "write_file",
                      "args": {"path": "hello.py", "content": "print('hi')\n"}}},
            {"thought": "done", "done": True, "summary": "created hello.py"},
        ],
        # No tester/debugger/verifier scripts: the simple profile has none.
    })
    team = TeamSpec.model_validate(yaml.safe_load(
        (ROOT / "config/teams" / "auto.yaml").read_text(encoding="utf-8-sig")))
    _orch, events, _rid, _settings = await drive_run(
        tmp_path, llm, "Create hello.py printing hi",
        decisions=[("approve", "")],
        team=team,
        workflow=_single_node_workflow(),
    )
    types = event_types(events)
    selected = next(e for e in events if e["type"] == "team.auto_selected")
    assert selected["shorthand"] == "auto"
    assert selected["selected"] == "simple"
    assert "quality.skipped" in types, (
        "the expanded simple profile must skip LLM quality rounds")
    finished = [e for e in events if e["type"] == "run.finished"][-1]
    assert finished.get("status") == "completed"


def _single_node_workflow():
    from sia.schemas.workflow import ConcurrencyConfig, WorkflowNode, WorkflowSpec

    return WorkflowSpec(
        workflow_id="wf-auto",
        name="auto single node",
        nodes=[WorkflowNode(
            id="s1", type="agent", title="build greeting",
            acceptance_criteria=["hello.py exists and runs"],
        )],
        concurrency=ConcurrencyConfig(max_total_nodes=10),
    )


# --------------------------------------------------------------------------
# GAP probes - Stage 3 features NOT yet implemented (expected to FAIL)
# --------------------------------------------------------------------------


def test_gap_auto_and_economy_profiles_exist():
    """§8 Profiles: auto + economy are required alongside simple/standard/
    advanced; goal-only run creation acts as the 'auto' shorthand."""
    from sia.core.teams import load_team_spec

    missing = []
    for name in ("auto", "economy"):
        try:
            load_team_spec(name)
        except KeyError:
            missing.append(name)
    assert not missing, f"profiles missing from config/teams: {missing} (PHASE_2_PLAN.md §8)"


def test_gap_run_draft_flow_exists():
    """§8 API surface: a run-draft flow returning normalized goal, resolved
    team/workflow preview, model policy, tools, budgets, assumptions and a
    validation result BEFORE confirmation."""
    server_src = (ROOT / "server" / "main.py").read_text(encoding="utf-8")
    assert "/api/runs/draft" in server_src, (
        "no run-draft endpoint in server/main.py (PHASE_2_PLAN.md §8)"
    )


def test_gap_team_lifecycle_events_emitted():
    """§8 Events: configuration compilation, validation, resolution, selection,
    and approval events must be emitted for replay + UI."""
    orch_src = (ROOT / "src" / "sia" / "core" / "orchestrator.py").read_text(encoding="utf-8")
    for event in ("team.selected", "team.resolved"):
        assert f'"{event}"' in orch_src, (
            f"orchestrator never emits '{event}' (PHASE_2_PLAN.md §8)"
        )
