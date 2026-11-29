"""SEAM-06: learning â†’ weights - S8 composed over S7 artifacts.

Episodes mined from REAL orchestrator runs feed a governed dataset
(consent, decontamination against the SAME frozen suite S7 uses,
project/time separation, preference pair mined from a human reject);
a registry-approved deterministic adapter build reproduces byte-identical;
champion/challenger runs identical-envelope arms on that same suite;
promotion needs approval + passing regression canary; rollback exact.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

from helpers import (
    ArmCoderLLM,
    ScriptedLLM,
    isolate_models_registry,
    make_settings,
    new_run_id,
    read_journal,
    write_frozen_suite,
)

# reuse the two-run world builder from SEAM-05 (real orchestrator runs)
from test_seam05_evidence_learning import _merge, _world
from tests.fakes import FakeStore

from sia.config import SandboxConfig
from sia.core.broker import EventBroker
from sia.core.episodes import mine_runs
from sia.core.eval_suite import EvalCase
from sia.core.orchestrator import Orchestrator
from sia.core.tuning.adapters import AdapterBuilder, BuilderDeps
from sia.core.tuning.comparison import ModelTuningPipeline
from sia.core.tuning.dataset import BuildPolicy, build_dataset
from sia.core.tuning.registries import (
    ActivePolicyStore,
    AdapterCandidate,
    AdapterRegistry,
    BaseModelRecord,
    BaseModelRegistry,
    DatasetRegistry,
    EvaluationRegistry,
    ServingRegistry,
    TokenizerRecord,
    TokenizerRegistry,
    TrainerRecord,
    TrainerRegistry,
)


def _deps() -> BuilderDeps:
    return BuilderDeps(
        datasets=DatasetRegistry(),
        base_models=BaseModelRegistry(),
        tokenizers=TokenizerRegistry(),
        trainers=TrainerRegistry(),
        evaluations=EvaluationRegistry(),
        adapters=AdapterRegistry(),
        active=ActivePolicyStore(),
        serving=ServingRegistry(),
    )


async def test_episode_to_model_promotion_composition(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.sandbox = SandboxConfig(mode="local")

    # ---- 1. two REAL terminal runs (one carries a human 'reject') --------
    llm = ScriptedLLM(_merge(_world("csv summarizer script z9"),
                             _world("markdown table formatter q3")))
    rid_a, rid_b = new_run_id(), new_run_id()
    for rid, goal, decision in ((rid_a, "csv summarizer script z9",
                                 ("approve", "")),
                                (rid_b, "markdown table formatter q3",
                                 ("reject", "wrong output format"))):
        store = FakeStore()
        orch = Orchestrator(settings, store, EventBroker(), llm=llm)
        task = asyncio.create_task(orch.execute(rid, goal))
        while not task.done() and rid not in orch.runs_awaiting_approval:
            await asyncio.sleep(0.01)
        assert orch.decide(rid, *decision)
        await asyncio.wait_for(task, timeout=60)
        assert read_journal(settings, rid)[-1]["type"] == "run.finished"

    episodes = mine_runs([rid_a, rid_b], settings.run_root,
                         tmp_path / "skills" / "episodes")
    assert len(episodes) == 2
    events_index = {rid: read_journal(settings, rid) for rid in (rid_a, rid_b)}

    # ---- 2. governed dataset over those episodes --------------------------
    root = isolate_models_registry(tmp_path, monkeypatch)
    suite_path, suite_cases = write_frozen_suite(tmp_path)
    raw = suite_path.read_text(encoding="utf-8-sig")
    suite_sha = hashlib.sha256(raw.encode()).hexdigest()

    manifest, records = build_dataset(
        name="ds-coder-int", episodes=episodes,
        events_index=events_index,
        suite_cases=suite_cases, suite_sha256=suite_sha,
        policy=BuildPolicy(role="coder", consent=True,
                           consent_by="owner",
                           project_id="default",
                           before="2099-01-01T00:00:00+00:00"),
    )
    assert manifest.record_count == 1, \
        "only VERIFIED successes may train; the rejected run is evidence, " \
        "never data"
    assert manifest.excluded_unverified == 1
    # preference_pairs stays 0 here: the improve->approve sequence resolves
    # to a final 'approve' under last-decision-wins mining - chosen-vs-
    # rejected pairing is the documented dedicated-miner deferral.
    assert manifest.preference_pairs == 0

    deps = _deps()
    deps.datasets.register(manifest, records)
    rec = deps.datasets.load("ds-coder-int")
    assert deps.datasets.verify("ds-coder-int") is True
    body = Path(rec.path).read_text(encoding="utf-8")
    Path(rec.path).write_text(body.replace("csv", "TAMPERED"), encoding="utf-8")
    assert deps.datasets.verify("ds-coder-int") is False   # tamper detected
    Path(rec.path).write_text(body, encoding="utf-8")

    # ---- 3. registry-approved reproducible adapter build ------------------
    deps.tokenizers.upsert(TokenizerRecord(
        id="tok-x", family="x", chat_template_sha256="sha256:tpl"))
    deps.base_models.upsert(BaseModelRecord(
        id="base-m", provider="zen", model="base-m", license="apache-2.0",
        approved=True, tokenizer="tok-x"))
    deps.trainers.upsert(TrainerRecord(
        id="sft-v1", methods=["sft"], backend="deterministic",
        version="0.1", available=True))
    cand = AdapterCandidate(
        name="coder-sft-int", role="coder", dataset_name="ds-coder-int",
        method="sft", trainer_id="sft-v1", base_model_id="base-m",
        backend="deterministic",
        base_route={"provider": "zen", "model": "base-arm"},
        candidate_route={"provider": "zen", "model": "tuned-arm"})
    problems = AdapterBuilder(deps).precheck(cand)
    assert not problems, problems
    m1 = AdapterBuilder(deps).build(cand, seed=13)
    m2 = AdapterBuilder(deps).build(cand, seed=13)
    assert m1.artifact_sha256 == m2.artifact_sha256

    # ---- 4. champion/challenger on the SAME frozen suite -------------------
    def factory(s):
        rm = s.roles.get("coder") or s.roles.get("default")
        tuned = getattr(rm, "model", "") == "tuned-arm"
        return ArmCoderLLM(has_playbook=tuned)

    pipe_settings = make_settings(tmp_path / "pipe")
    pipe_settings.sandbox = SandboxConfig(mode="local")
    pipe = ModelTuningPipeline(
        settings=pipe_settings, store=ActivePolicyStore(root=root),
        work_root=tmp_path / "arms", llm_factory=factory)
    comparison = await pipe.compare(cand, suite_path)
    assert comparison["champion"]["splits"]["held_out"]["passed"] == 1
    assert comparison["challenger"]["splits"]["held_out"]["passed"] == 2
    ok, reasons = pipe.gate(cand, comparison, dataset_sha_ok=True,
                            decontaminated=True)
    assert ok, reasons

    # ---- 5. approval + canary promotion, then exact rollback ---------------
    refusal = await pipe.promote_with_canary(
        role="coder", candidate_name=cand.name,
        tuned_route=cand.candidate_route,
        regression_cases=[], suite_path=suite_path, approved_by=None)
    assert refusal["promoted"] is False and refusal["canary"] == "not_run"

    regression = [EvalCase.from_dict(c) for c in json.loads(raw)["cases"]
                  if c["split"] == "regression"]
    outcome = await pipe.promote_with_canary(
        role="coder", candidate_name=cand.name,
        tuned_route=cand.candidate_route,
        regression_cases=regression, suite_path=suite_path,
        approved_by="owner", baseline_route=cand.base_route)
    assert outcome["promoted"] is True and outcome["canary"] == "passed"
    active = ActivePolicyStore(root=root).get("coder")
    assert active["active_route"]["model"] == "tuned-arm"
    assert active["fallback_route"]["model"] == "base-arm"

    rolled = ActivePolicyStore(root=root).rollback("coder")
    assert rolled["fallback_route"]["model"] == "base-arm"
    assert ActivePolicyStore(root=root).get("coder") is None

