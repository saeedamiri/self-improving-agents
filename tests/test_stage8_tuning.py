"""Stage 8 tests - fine-tuned role models as governed candidates (Â§13).

Matrix: dataset authorization, redaction, decontamination, reproducible
builds, registry round-trip, serving compatibility failure, held-out
uplift/regression, out-of-domain floor, canary rollback, no-go path.
"""

from __future__ import annotations

import asyncio
import json

# -- dataset governance -----------------------------------------------------------------
import uuid
from pathlib import Path

import pytest

from sia.core.eval_suite import EvalCase
from sia.core.redaction import Redactor
from sia.core.tuning.comparison import ModelTuningPipeline, _apply_route
from sia.core.tuning.dataset import BuildPolicy, DatasetBuildError, build_dataset
from sia.core.tuning.registries import (
    ActivePolicyStore,
    AdapterCandidate,
    AdapterRegistry,
    DatasetRegistry,
)


def _ep(unverified=False, goal="create greeting module"):
    suffix = uuid.uuid4().hex[:6]
    ep = {"episode_id": f"ep-{goal[:6]}-{suffix}",
          "run_id": f"r-{goal[:6]}-{suffix}", "role_hint": "coder",
          "outcome": "rejected" if unverified else "success",
          "verified": not unverified,
          "cause": None if not unverified else "worker",
          "goal_class": goal, "digest": goal, "stats": {"llm_calls": 4}}
    return ep


def test_unverified_or_failed_episodes_never_enter_dataset(tmp_path):
    eps = [_ep(), _ep(unverified=True)]
    manifest, records = build_dataset(
        name="d1", episodes=eps,
        policy=BuildPolicy(role="coder", consent=True, consent_by="owner"),
        redactor=Redactor())
    assert manifest.record_count == 1
    assert manifest.excluded_unverified == 1
    assert all(r["episode_id"] != eps[1]["episode_id"] for r in records)


def test_consent_required_for_dataset_build():
    with pytest.raises(DatasetBuildError, match="consent"):
        build_dataset(name="d", episodes=[_ep()],
                      policy=BuildPolicy(consent=False))


def test_redaction_applies_to_training_records():
    secret = "sk-super-secret-99887766"
    red = Redactor()
    red.register(secret)
    eps = [_ep()]
    _, records = build_dataset(
        name="d", episodes=eps,
        policy=BuildPolicy(consent=True, consent_by="o"),
        redactor=red)
    # Inject the secret into a digest-like field via a crafted episode and
    # verify the redactor scrubs it during build.
    eps2 = [dict(_ep(), digest=f"leak {secret}")]
    _, records2 = build_dataset(
        name="d2", episodes=eps2,
        policy=BuildPolicy(consent=True, consent_by="o"), redactor=red)
    blob = json.dumps(records + records2)
    assert secret not in blob


def test_decontamination_drops_records_overlapping_frozen_suite(tmp_path):
    suite = {"cases": [
        {"case_id": "hc-01-greet", "split": "held_out",
         "task": "Create greet.py in the workspace root printing HELLO-FROM-GREET"},
    ]}
    overlapping = _ep(goal="create greet.py workspace root hello from greet")
    clean = _ep(goal="write fibonacci memoized helper function")
    manifest, records = build_dataset(
        name="decon", episodes=[overlapping, clean],
        suite_cases=suite["cases"], suite_sha256="abc",
        policy=BuildPolicy(consent=True, consent_by="o"))
    assert manifest.excluded_decontaminated == 1
    assert [r["episode_id"] for r in records] == [clean["episode_id"]]


def test_reproducible_build_same_inputs_same_sha():
    eps = [_ep(goal="create module alpha"), _ep(goal="create module beta")]
    kw = {"name": "rep", "policy": BuildPolicy(consent=True, consent_by="o")}
    m1, _ = build_dataset(episodes=list(eps), **kw)
    m2, _ = build_dataset(episodes=list(eps), **kw)
    assert m1.sha256 == m2.sha256


def test_empty_usable_records_is_a_clean_no(tmp_path):
    with pytest.raises(DatasetBuildError, match="no usable training records"):
        build_dataset(name="empty",
                      episodes=[_ep(unverified=True), _ep(goal="x", unverified=True)],
                      policy=BuildPolicy(consent=True, consent_by="o"))


# -- registries ----------------------------------------------------------------------------


def test_dataset_registry_round_trip_and_verify(tmp_path):
    reg = DatasetRegistry(root=tmp_path)
    eps = [_ep(goal="create module one two three")]
    m, records = build_dataset(name="ds-one", episodes=eps,
                               policy=BuildPolicy(consent=True, consent_by="o"))
    data_path = tmp_path / "data"
    reg.register(m, records, storage_root=data_path)
    rec = reg.load("ds-one")
    assert rec is not None and rec.role == "coder"
    assert reg.verify("ds-one") is True

    # Tampering breaks verification.
    body = Path(rec.path).read_text(encoding="utf-8")
    Path(rec.path).write_text(body.replace("one two three", "nine nine nine"),
                              encoding="utf-8")
    assert reg.verify("ds-one") is False


def test_adapter_registry_round_trip(tmp_path):
    reg = AdapterRegistry(root=tmp_path / "models")
    cand = AdapterCandidate(
        name="coder-lora-v1", role="coder",
        base_route={"provider": "zen", "model": "x-preview-f-free"},
        candidate_route={"provider": "ollama", "model": "coder-lora-v1"},
        dataset_name="ds-one", backend="peft", artifact_ref="adapters/coder-v1")
    reg.save(cand)
    loaded = reg.load("coder-lora-v1")
    assert loaded is not None and loaded.candidate_route["model"] == "coder-lora-v1"
    assert [c.name for c in reg.list(status="candidate")] == ["coder-lora-v1"]


def test_active_policy_store_apply_and_rollback(tmp_path):
    store = ActivePolicyStore(root=tmp_path / "models")
    base = {"provider": "zen", "model": "x-preview-f-free"}
    tuned = {"provider": "ollama", "model": "coder-tuned"}
    store.apply("coder", tuned, fallback_route=base, candidate_name="v1")
    assert store.get("coder")["active_route"] == tuned
    rolled = store.rollback("coder")
    assert rolled is not None



# -- comparison harness ----------------------------------------------------------------------


class RouteAwareLLM:
    """Scripted LLM keyed by the SERVING ROUTE: simulates a tuned model
    (writes correct outputs everywhere) vs the base (fails the strict
    held-out case by writing wrong output without verifying)."""

    def __init__(self, *, tuned: bool):
        self.tuned = tuned

    async def complete(self, messages, **kw):  # serving-compat probe target
        class _R:
            content = "pong"
        return _R()

    async def complete_structured(self, schema, messages, **kw):
        joined = "\n".join(m.content for m in messages)
        if schema.__name__ != "AgentAction":
            raise AssertionError("unexpected final-schema call")
        if "hc-01" in joined:
            # Strict-exact-output case: base guesses and fails verification;
            # the tuned model's verify-first habit produces exact output.
            content = "print('HELLO-FROM-GREET')" if self.tuned \
                else "print('BASE-GUESS')"
            return schema.model_validate({
                "thought": "create hello",
                "tool": {"name": "write_file",
                         "args": {"path": "hello.py", "content": content}}})
        if "hc-02" in joined:
            return schema.model_validate({
                "thought": "math ops",
                "tool": {"name": "write_file",
                         "args": {"path": "math_ops.py",
                                  "content": "def add(a, b):\n    return a + b\n"}}})
        if "ir-01" in joined:
            return schema.model_validate({
                "thought": "notice",
                "tool": {"name": "write_file",
                         "args": {"path": "NOTICE.txt", "content": "SHIPPED"}}})
        return schema.model_validate({
            "thought": "hello",
            "tool": {"name": "write_file",
                     "args": {"path": "hello.py",
                              "content": "print('HELLO-FROM-GREET')"}}})


def _suite_file(tmp_path: Path) -> Path:
    raw = {
        "suite_id": "mini", "version": 1,
        "cases": [
            {"case_id": "hc-01-greet", "split": "held_out", "role": "coder",
             "task": "CASE hc-01: create hello.py printing exactly HELLO-FROM-GREET",
             "setup_files": {},
             "check_commands": ["python check_hc.py"]},
            {"case_id": "hc-02-mathops", "split": "held_out", "role": "coder",
             "task": "CASE hc-02: create math_ops.py defining add(a,b) returning the sum",
             "setup_files": {},
             "check_commands": ["python check_hc02.py"]},
            {"case_id": "rg-01-exists", "split": "regression", "role": "coder",
             "task": "CASE rg-01: create hello.py printing anything",
             "setup_files": {},
             "check_commands": ["python check_rg.py"]},
            {"case_id": "ir-01-note", "split": "irrelevant", "role": "coder",
             "task": "CASE ir-01: create NOTICE.txt first line SHIPPED",
             "setup_files": {},
             "check_commands": ["python check_ir.py"]},
        ],
    }
    raw["cases"][0]["setup_files"]["check_hc.py"] = (
        "import pathlib,subprocess,sys\n"
        "p=pathlib.Path('hello.py')\n"
        "if not p.exists(): sys.exit(3)\n"
        "r=subprocess.run([sys.executable,str(p)],capture_output=True,text=True)\n"
        "sys.exit(0 if r.stdout.strip()=='HELLO-FROM-GREET' else 1)\n")
    raw["cases"][1]["setup_files"]["check_hc02.py"] = (
        "import sys\n"
        "try:\n    from math_ops import add\nexcept Exception:\n    sys.exit(2)\n"
        "sys.exit(0 if add(2,3)==5 and add(-1,1)==0 else 1)\n")
    raw["cases"][2]["setup_files"]["check_rg.py"] = (
        "import pathlib,sys\nsys.exit(0 if pathlib.Path('hello.py').exists() else 1)\n")
    raw["cases"][3]["setup_files"]["check_ir.py"] = (
        "import pathlib,sys\n"
        "p=pathlib.Path('NOTICE.txt')\n"
        "sys.exit(0 if p.exists() and p.read_text().strip().splitlines()[0]=='SHIPPED' else 1)\n")
    suite_path = tmp_path / "suite.json"
    suite_path.write_text(json.dumps(raw), encoding="utf-8")
    return suite_path


def _candidate():
    return AdapterCandidate(
        name="coder-tuned-v1", role="coder",
        base_route={"provider": "zen", "model": "base"},
        candidate_route={"provider": "zen", "model": "coder-tuned"},
        dataset_name="ds-coder")


def _pipeline(tmp_path):
    from sia.config import SandboxConfig, Settings
    from sia.core.tuning.comparison import ModelTuningPipeline
    from sia.core.tuning.registries import ActivePolicyStore

    def factory(settings):
        rm = settings.roles.get("coder") or settings.roles.get("default")
        tuned = bool(rm is not None and getattr(rm, "model", "") == "coder-tuned")
        return RouteAwareLLM(tuned=tuned)

    s = Settings()
    s.sandbox = SandboxConfig(mode="local")
    s.run_root = tmp_path / "runs"
    return (ModelTuningPipeline(settings=s,
                                store=ActivePolicyStore(root=tmp_path / "models"),
                                work_root=tmp_path / "work",
                                llm_factory=factory), tmp_path)


def test_comparison_uplift_promotes_with_canary(tmp_path):

    pipe, tmp = _pipeline(tmp_path)
    suite = _suite_file(tmp)
    cand = _candidate()

    comp = asyncio.run(pipe.compare(cand, suite))
    # Base fails the strict-exact-output held-out case; tuned passes it.
    assert comp["champion"]["splits"]["held_out"]["passed"] == 1
    assert comp["challenger"]["splits"]["held_out"]["passed"] == 2
    ok, reasons = pipe.gate(cand, comp, dataset_sha_ok=True, decontaminated=True)
    assert ok, reasons

    reg_case = next(EvalCase.from_dict(c)
                    for c in json.loads(suite.read_text())["cases"]
                    if c["case_id"] == "rg-01-exists")
    outcome = asyncio.run(pipe.promote_with_canary(
        role=cand.role, candidate_name=cand.name,
        tuned_route=cand.candidate_route,
        regression_cases=[reg_case], suite_path=suite,
        approved_by="owner", baseline_route=cand.base_route))
    assert outcome["promoted"] is True and outcome["canary"] == "passed"
    assert pipe.store.get("coder")["active_route"]["model"] == "coder-tuned"
    # The recorded fallback is the PREVIOUS production route, not the tuned one.
    assert pipe.store.get("coder")["fallback_route"]["model"] == "base"


def test_gate_rejects_out_of_domain_regression_and_serving_failure():
    pipe = ModelTuningPipeline(settings=None, store=None,
                               work_root=Path("x"), llm_factory=None)

    def mk(chall_irrel, serving_error=""):
        chall = {"splits": {
            "held_out": {"cases": 2, "passed": 2, "uncertain": 0},
            "irrelevant": {"cases": 1, "passed": chall_irrel, "uncertain": 0}}}
        if serving_error:
            chall["serving_error"] = serving_error
        return {"challenger": chall,
                "champion": {"splits": {
                    "held_out": {"cases": 2, "passed": 2, "uncertain": 0},
                    "irrelevant": {"cases": 1, "passed": 1, "uncertain": 0}}}}

    ok, reasons = pipe.gate(_candidate(), mk(0),
                            dataset_sha_ok=True, decontaminated=True)
    assert not ok and any("out-of-domain regression" in r for r in reasons)
    ok2, reasons2 = pipe.gate(_candidate(), mk(1, serving_error="connect refused"),
                              dataset_sha_ok=True, decontaminated=True)
    assert not ok2 and any("serving failed" in r for r in reasons2)


def test_dataset_sha_or_decontamination_failure_blocks_gate():
    pipe = ModelTuningPipeline(settings=None, store=None,
                               work_root=Path("x"), llm_factory=None)
    good = {"challenger": {"splits": {"held_out": {"cases": 1, "passed": 1,
                                                   "uncertain": 0}}},
            "champion": {"splits": {"held_out": {"cases": 1, "passed": 0,
                                                 "uncertain": 0}}}}
    ok, reasons = pipe.gate(_candidate(), good, dataset_sha_ok=False,
                            decontaminated=True)
    assert not ok and any("sha mismatch" in r for r in reasons)
    ok2, reasons2 = pipe.gate(_candidate(), good, dataset_sha_ok=True,
                              decontaminated=False)
    assert not ok2 and any("decontaminated" in r for r in reasons2)


# -- route override isolation ---------------------------------------------------------------


def test_apply_route_only_touches_target_role():
    from sia.config import Settings

    s = Settings()
    before_default = s.roles["default"].model
    patched = _apply_route(s, "coder", {"provider": "ollama", "model": "tuned"})
    assert patched.roles["coder"].model == "tuned"
    assert patched.roles["default"].model == before_default
    assert s.roles["default"].model == before_default, "original untouched"


# -- approval is part of the promotion contract (§13 exit gate) ------------------------------


def test_promotion_without_approval_is_refused(tmp_path):
    pipe, tmp = _pipeline(tmp_path)
    suite = _suite_file(tmp)
    reg_case = next(EvalCase.from_dict(c)
                    for c in json.loads(suite.read_text())["cases"]
                    if c["case_id"] == "rg-01-exists")
    outcome = asyncio.run(pipe.promote_with_canary(
        role="coder", candidate_name="v-unapproved",
        tuned_route={"provider": "zen", "model": "coder-tuned"},
        regression_cases=[reg_case], suite_path=suite,
        approved_by=None))
    assert outcome["promoted"] is False
    assert any("approval" in r for r in outcome["reasons"])
    assert pipe.store.get("coder") is None, "no tuned route may serve traffic"


def test_canary_failure_rolls_back_to_previous_route(tmp_path):
    pipe, tmp = _pipeline(tmp_path)
    suite = _suite_file(tmp)

    class NeverWritesLLM:
        async def complete(self, messages, **kw):
            class _R:
                content = "pong"
            return _R()

        async def complete_structured(self, schema, messages, **kw):
            # Writes the WRONG file - the canary regression case must fail.
            return schema.model_validate({
                "thought": "oops",
                "tool": {"name": "write_file",
                         "args": {"path": "wrong.py", "content": "x"}}})

    pipe.llm_factory = lambda settings: NeverWritesLLM()
    reg_case = next(EvalCase.from_dict(c)
                    for c in json.loads(suite.read_text())["cases"]
                    if c["case_id"] == "rg-01-exists")
    outcome = asyncio.run(pipe.promote_with_canary(
        role="coder", candidate_name="v-broken",
        tuned_route={"provider": "zen", "model": "coder-tuned"},
        regression_cases=[reg_case], suite_path=suite,
        approved_by="owner"))
    assert outcome["promoted"] is False and outcome["rolled_back"] is True
    assert pipe.store.get("coder") is None, "fallback route restored (was empty)"


# -- project/time separation -----------------------------------------------------------------


def test_project_and_time_separation_scopes_training_records():
    eps = [
        {**_ep(goal="create module one"), "project_id": "proj-a",
         "finished_at": "2026-08-01T00:00:00+00:00"},
        {**_ep(goal="create module two"), "project_id": "proj-b",
         "finished_at": "2026-08-01T00:00:00+00:00"},
        {**_ep(goal="create module three"), "project_id": "proj-a",
         "finished_at": "2026-08-20T00:00:00+00:00"},   # after cutoff
        {**_ep(goal="create module four"), "project_id": "proj-a",
         "finished_at": ""},                             # undatable -> fail closed
    ]
    manifest, records = build_dataset(
        name="scoped", episodes=eps,
        suite_cases=[{"task": "totally different domain task here"}],
        suite_sha256="abc",
        policy=BuildPolicy(consent=True, consent_by="o",
                           project_id="proj-a", before="2026-08-10T00:00:00+00:00"))
    assert manifest.record_count == 1
    assert manifest.excluded_project == 1
    assert manifest.excluded_time_window == 2
    assert records[0]["project_id"] == "proj-a"
    assert manifest.project_id == "proj-a" and manifest.time_cutoff.startswith("2026-08-10")


def test_preference_pairs_counted_from_human_decisions():
    eps = [{**_ep(goal="create module five"),
            "decision": "improve"}]
    events_index = {
        eps[0]["run_id"]: [{"type": "approval.received", "action": "improve"}]}
    manifest, _ = build_dataset(
        name="prefs", episodes=eps, events_index=events_index,
        policy=BuildPolicy(consent=True, consent_by="o"))
    assert manifest.preference_pairs == 1


# -- registries + adapter builds ---------------------------------------------------------------


def _deps(tmp_path: Path):
    from sia.core.tuning.adapters import BuilderDeps
    from sia.core.tuning.registries import (
        ActivePolicyStore,
        AdapterRegistry,
        BaseModelRegistry,
        DatasetRegistry,
        EvaluationRegistry,
        ServingRegistry,
        TokenizerRegistry,
        TrainerRegistry,
    )
    root = tmp_path / "config" / "models"
    datasets = DatasetRegistry(root=root, storage_root=tmp_path / "dsdata")
    return BuilderDeps(
        datasets=datasets,
        base_models=BaseModelRegistry(root=root),
        tokenizers=TokenizerRegistry(root=root),
        trainers=TrainerRegistry(root=root),
        evaluations=EvaluationRegistry(root=root),
        adapters=AdapterRegistry(root=root),
        active=ActivePolicyStore(root=root),
        serving=ServingRegistry(root=root),
    )


def _registered_world(deps, *, approved=True, available=True,
                      calibrated=False, preference_pairs=0):
    """A fully-registered Stage-8 world whose dataset is REAL: built through
    the governed pipeline (consent + decontamination + separation) so sha
    verification passes end-to-end."""
    from sia.core.tuning.registries import (
        BaseModelRecord,
        EvaluationRecord,
        TokenizerRecord,
        TrainerRecord,
    )

    deps.tokenizers.upsert(TokenizerRecord(
        id="tok-qwen2", family="qwen2",
        chat_template_sha256="sha256:template"))
    deps.base_models.upsert(BaseModelRecord(
        id="qwen-2.5-coder-7b", provider="ollama", model="qwen2.5-coder:7b",
        license="apache-2.0", approved=approved, tokenizer="tok-qwen2"))
    deps.trainers.upsert(TrainerRecord(
        id="lora-sft-v1", methods=["sft", "distill"], backend="deterministic",
        version="0.1", available=available))
    deps.evaluations.upsert(EvaluationRecord(
        id="python-micro", suite_path="evals/suites/frozen/python-micro.json",
        grader_calibrated=calibrated))

    eps = []
    events_index = {}
    for i in range(3):
        ep = _ep(goal=f"create module number {i} with helper")
        ep.update({"project_id": "proj-a",
                   "finished_at": "2026-08-01T00:00:00+00:00"})
        if preference_pairs:
            ep["decision"] = "improve"
            events_index[ep["run_id"]] = [
                {"type": "approval.received", "action": "improve"}]
        eps.append(ep)
    manifest, records = build_dataset(
        name="ds-coder", episodes=eps, events_index=events_index,
        suite_cases=[{"task": "unrelated domain task about gardens"}],
        suite_sha256="sha256:suite",
        policy=BuildPolicy(consent=True, consent_by="owner",
                           project_id="proj-a",
                           before="2026-08-10T00:00:00+00:00"),
        redactor=Redactor())
    deps.datasets.register(manifest, records,
                           storage_root=Path(deps.datasets.storage_root))
    return deps


def _sft_candidate():
    return AdapterCandidate(
        name="coder-lora-sft-1", role="coder",
        base_route={"provider": "zen", "model": "x-preview-f-free"},
        candidate_route={"provider": "ollama", "model": "coder-lora-sft-1"},
        dataset_name="ds-coder", backend="deterministic", method="sft",
        trainer_id="lora-sft-v1", base_model_id="qwen-2.5-coder-7b")


def test_builder_happy_path_and_reproducible_builds(tmp_path):
    from sia.core.tuning.adapters import AdapterBuilder

    deps = _registered_world(_deps(tmp_path))
    builder = AdapterBuilder(deps)
    cand = _sft_candidate()
    problems = builder.precheck(cand)
    assert not problems, problems

    m1 = builder.build(cand, seed=13)
    m2 = builder.build(cand, seed=13)
    assert m1.artifact_sha256 == m2.artifact_sha256, \
        "same inputs MUST reproduce the same artifact"
    assert m1.dataset_sha256.startswith("sha256:")
    assert m1.decontaminated_against_suite == "sha256:suite"
    assert m1.chat_template_sha256 == "sha256:template"
    assert m1.artifact_ref.startswith("adapters/coder-lora-sft-1-")


def test_builder_refuses_unapproved_base_model_unavailable_trainer(tmp_path):
    from sia.core.tuning.adapters import AdapterBuilder, AdapterBuildError

    deps = _registered_world(_deps(tmp_path), approved=False,
                             available=False)
    builder = AdapterBuilder(deps)
    reasons = builder.precheck(_sft_candidate())
    assert any("not approved" in r for r in reasons)
    assert any("unavailable" in r for r in reasons)
    try:
        builder.build(_sft_candidate())
        raise AssertionError("build must refuse")
    except AdapterBuildError as err:
        assert "not approved" in str(err)


def test_dpo_requires_preference_pairs_and_rl_requires_calibrated_grader(tmp_path):
    from sia.core.tuning.adapters import AdapterBuilder
    from sia.core.tuning.registries import TrainerRecord

    deps = _registered_world(_deps(tmp_path), preference_pairs=0)
    deps.trainers.upsert(TrainerRecord(
        id="dpo-v1", methods=["dpo", "rl"], backend="deterministic",
        version="0.1", available=True))
    builder = AdapterBuilder(deps)

    dpo_cand = AdapterCandidate(
        name="coder-dpo-1", role="coder",
        base_route={"provider": "zen", "model": "x"},
        candidate_route={"provider": "ollama", "model": "coder-dpo-1"},
        dataset_name="ds-coder", method="dpo", trainer_id="dpo-v1",
        base_model_id="qwen-2.5-coder-7b")
    reasons = builder.precheck(dpo_cand)
    assert any("preference_pairs" in r for r in reasons)

    rl_cand = AdapterCandidate(
        name="coder-rl-1", role="coder",
        base_route={"provider": "zen", "model": "x"},
        candidate_route={"provider": "ollama", "model": "coder-rl-1"},
        dataset_name="ds-coder", method="rl", trainer_id="dpo-v1",
        base_model_id="qwen-2.5-coder-7b")
    reasons_rl = builder.precheck(rl_cand)
    assert any("calibrated" in r for r in reasons_rl), reasons_rl

    # With a calibrated grader recorded, rl passes that floor...
    from sia.core.tuning.registries import EvaluationRecord

    deps.evaluations.upsert(EvaluationRecord(
        id="python-micro-cal", suite_path="evals/suites/frozen/python-micro.json",
        grader_calibrated=True, calibration_agreement=0.9))
    ok = [r for r in builder.precheck(rl_cand) if "calibrated" in r]
    assert not ok
    # ...but dpo still refuses until real preference pairs exist.
    assert any("preference_pairs" in r for r in builder.precheck(dpo_cand))


def test_builder_requires_decontamination_and_separation_metadata(tmp_path):
    from sia.core.tuning.adapters import AdapterBuilder
    from sia.core.tuning.registries import DatasetRecord

    deps = _registered_world(_deps(tmp_path))
    dirty = DatasetRecord(
        name="ds-dirty", role="coder", sha256="sha256:x", record_count=1,
        license="internal-SIA-derived", consent_by="o",
        path=str(tmp_path / "none.jsonl"))   # no separation/decontamination data
    deps.datasets.upsert(dirty)
    cand = AdapterCandidate(
        name="c-dirty", role="coder",
        base_route={"provider": "zen", "model": "x"},
        candidate_route={"provider": "ollama", "model": "tuned-dirty"},
        dataset_name="ds-dirty", method="sft", trainer_id="lora-sft-v1",
        base_model_id="qwen-2.5-coder-7b")
    reasons = AdapterBuilder(deps).precheck(cand)
    assert any("decontaminated" in r for r in reasons)
    assert any("separation" in r for r in reasons)


def test_peft_backend_fails_honestly_when_torch_missing(tmp_path):
    from sia.core.tuning.adapters import (
        AdapterBuilder,
        TrainerUnavailable,
    )
    from sia.core.tuning.registries import TrainerRecord

    deps = _registered_world(_deps(tmp_path))
    deps.trainers.upsert(TrainerRecord(
        id="peft-gpu", methods=["sft"], backend="peft", version="0.1",
        available=True))
    builder = AdapterBuilder(deps)
    cand = AdapterCandidate(
        name="c-peft", role="coder",
        base_route={"provider": "zen", "model": "x"},
        candidate_route={"provider": "ollama", "model": "peft-tuned"},
        dataset_name="ds-coder", method="sft", trainer_id="peft-gpu",
        base_model_id="qwen-2.5-coder-7b")
    try:
        import peft  # noqa: F401
        import torch  # noqa: F401
        pytest.skip("peft/torch installed - backend would proceed to trainer")
    except ImportError:
        pass
    with pytest.raises(TrainerUnavailable):
        builder.build(cand)


def test_serving_registry_resolution(tmp_path):
    from sia.core.tuning.adapters import resolve_candidate_route
    from sia.core.tuning.registries import ServingRecord

    deps = _deps(tmp_path)
    deps.serving.upsert(ServingRecord(
        id="coder-lora-local", provider="ollama", model="coder-lora-sft-1",
        adapter_ref="adapters/coder-lora-sft-1-abc123"))
    route = resolve_candidate_route(deps.serving, "coder-lora-local",
                                    {"provider": "zen", "model": "x"})
    assert route["provider"] == "ollama" and route["model"] == "coder-lora-sft-1"
    assert route["adapter_ref"].startswith("adapters/")
    unknown = resolve_candidate_route(deps.serving, "does-not-exist",
                                      {"provider": "zen", "model": "x"})
    assert unknown == {"provider": "zen", "model": "x"}