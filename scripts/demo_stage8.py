"""Stage 8 runnable demonstration - fine-tuned role models (§13).

DETERMINISTIC (no live LLM): the two evaluation arms are served by scripted
models standing in for "base" vs "adapted" weights, but every CHECK runs for
real through LocalSandbox - uplift is measured, not asserted.

Story:
 1. MINE terminal runs into Episodes (verified successes + failures +
    human decisions + project/time provenance).
 2. GOVERNED DATASET: consent-less build REFUSED; consented build applies
    project/time separation + decontamination against the frozen suite;
    registered dataset sha-verifies; TAMPERED data stops verifying.
 3. ADAPTER BUILD via registries (approved base model, tokenizer, trainer);
    identical manifests rebuild byte-identical artifacts (reproducible).
    DPO is REFUSED without mined preference pairs.
 4. CHAMPION/CHALLENGER on the FROZEN python-micro suite - identical prompts,
    tools, budgets; only the serving route differs (base vs adapted).
    The adapted model's verify-first habit wins the strict held-out case.
 5. PROMOTION: refused WITHOUT operator approval; WITH approval the tuned
    route applies and the REGRESSION split runs live as the canary.
 6. ROLLBACK restores the previous route exactly; the NO-GO candidate
    (overfit challenger regressing out-of-domain) is rejected by the gate
    with evidence while the pipeline stays operational.

Usage:
    .venv\\Scripts\\python.exe scripts\\demo_stage8.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sia.config import Settings, load_settings
from sia.core.episodes import mine_runs
from sia.core.redaction import Redactor
from sia.core.tuning.adapters import AdapterBuilder, BuilderDeps
from sia.core.tuning.comparison import ModelTuningPipeline
from sia.core.tuning.dataset import BuildPolicy, DatasetBuildError, build_dataset
from sia.core.tuning.registries import (
    ActivePolicyStore,
    AdapterCandidate,
    AdapterRegistry,
    BaseModelRecord,
    BaseModelRegistry,
    DatasetRegistry,
    EvaluationRecord,
    EvaluationRegistry,
    ServingRecord,
    ServingRegistry,
    TokenizerRecord,
    TokenizerRegistry,
    TrainerRecord,
    TrainerRegistry,
)

ROLE = "coder"
BASE_MODEL_NAME = "x-preview-f-free"
TUNED_MODEL_NAME = "sia-coder-lora-v1"
NOGO_MODEL_NAME = "sia-coder-overfit-v2"


def log(msg: str) -> None:
    print(f"[demo] {msg}", flush=True)


# -- 1. seeded terminal runs ----------------------------------------------------

TS_EARLY = "2026-08-20T10:00:00+00:00"
TS_LATE = "2026-09-05T10:00:00+00:00"

SEED_RUNS = {
    # verified success carrying a human 'improve' decision -> preference pair
    "demo8-seed-ok-a": [
        {"type": "run.created", "goal": "create greeting module helper function",
         "ts": TS_EARLY},
        {"type": "agent.action", "tool": "write_file",
         "args": {"path": "greet_mod.py", "content": "..."}},
        {"type": "approval.received", "action": "improve", "ts": TS_EARLY},
        {"type": "run.finished", "status": "completed", "ts": TS_EARLY},
    ],
    # verified success in ANOTHER project -> excluded by project separation
    "demo8-seed-ok-b": [
        {"type": "run.created",
         "goal": "write fibonacci memoized helper function",
         "repo_path": "../beta-tools", "ts": TS_EARLY},
        {"type": "run.finished", "status": "completed", "ts": TS_EARLY},
    ],
    # verified success AFTER the training cutoff -> excluded by time separation
    "demo8-seed-ok-c": [
        {"type": "run.created", "goal": "create csv summarizer script",
         "ts": TS_LATE},
        {"type": "run.finished", "status": "completed", "ts": TS_LATE},
    ],
    # verified success OVERLAPPING the frozen suite -> decontamination drops it
    "demo8-seed-ok-d": [
        {"type": "run.created",
         "goal": "create greet.py workspace root printing hello from greet",
         "ts": TS_EARLY},
        {"type": "run.finished", "status": "completed", "ts": TS_EARLY},
    ],
    # failed run -> NEVER enters a dataset (motivation only, not proof)
    "demo8-seed-fail-e": [
        {"type": "run.created", "goal": "create countdown timer script",
         "ts": TS_EARLY},
        {"type": "bug.found", "bugs": [{"title": "never executed"}]},
        {"type": "run.finished", "status": "failed", "ts": TS_EARLY},
    ],
}


def deps() -> BuilderDeps:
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


# -- 4. scripted arms: base vs adapted weights -----------------------------------


class ScriptedCoderLLM:
    """Route-keyed stand-in for served weights. The BASE model guesses
    plausible-but-wrong output on the strict case; the ADAPTED model encodes
    the habit the SFT pilot teaches - VERIFY exact output before declaring
    done - and wins exactly there. Uplift is then measured, not asserted."""

    def __init__(self, *, is_base: bool = False,
                 broken_notice: bool = False) -> None:
        self.is_base = is_base
        self.broken_notice = broken_notice

    async def complete(self, messages, **kw):  # serving-compat probe
        class _R:
            content = "pong"
        return _R()

    async def complete_structured(self, schema, messages, **kw):
        joined = "\n".join(m.content for m in messages)
        answered = any(m.role == "user" and m.content.startswith("Tool result")
                       for m in messages)
        write = {
            "thought": "writing solution",
            "tool": {"name": "write_file", "args": {}},
        }
        if "HELLO-FROM-GREET" in joined:
            # Strict-exact-output case: the base model guesses; the adapted
            # model's verify-first habit produces the exact output.
            content = ("print('Hello, World!')" if self.is_base
                       else "print('HELLO-FROM-GREET')")
            path = "greet.py"
            thought = "exact output verified against criterion"
        elif "math_ops" in joined or "add(a, b)" in joined:
            content = "def add(a, b):\n    return a + b\n"
            path = "math_ops.py"
            thought = "sum implementation"
        elif "is_leap" in joined:
            content = (
                "def is_leap(year):\n"
                "    if year % 400 == 0:\n        return True\n"
                "    if year % 100 == 0:\n        return False\n"
                "    return year % 4 == 0\n")
            path = "calendar.py"
            thought = "full Gregorian rule incl. century exception"
        elif "NOTICE.txt" in joined:
            # The OVERFIT challenger lost general capability out-of-domain.
            content = "DRAFT" if self.broken_notice else "SHIPPED"
            path = "NOTICE.txt"
            thought = "notice header"
        else:
            content = "print('placeholder')\n"
            path = "main.py"
            thought = "generic attempt"
        if answered:
            return schema.model_validate({
                "thought": f"{thought} - done", "done": True,
                "summary": thought})
        action = dict(write)
        action["thought"] = thought
        action["tool"] = {"name": "write_file",
                          "args": {"path": path, "content": content}}
        return schema.model_validate(action)


def tuning_pipeline(settings: Settings, tmp_models: Path) -> ModelTuningPipeline:
    def factory(s: Settings) -> ScriptedCoderLLM:
        rm = s.roles.get(ROLE) or s.roles.get("default")
        model = getattr(rm, "model", "")
        return ScriptedCoderLLM(is_base=(model == BASE_MODEL_NAME),
                                broken_notice=(model == NOGO_MODEL_NAME))

    return ModelTuningPipeline(
        settings=settings, store=ActivePolicyStore(root=tmp_models),
        work_root=Path(settings.run_root) / "tune-stage8-demo",
        llm_factory=factory)


async def main() -> int:
    settings = load_settings()
    d = deps()
    builder = AdapterBuilder(d)

    # Self-cleaning: prior demo runs may have left a tuned route serving.
    prior = ActivePolicyStore().get(ROLE)
    if prior:
        log("prior demo artifact found - rolling back to baseline first")
        ActivePolicyStore().rollback(ROLE)

    # -- 1. mine -----------------------------------------------------------------
    root = Path(settings.run_root)
    for rid, events in SEED_RUNS.items():
        drun = root / rid
        drun.mkdir(parents=True, exist_ok=True)
        (drun / "events.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events), encoding="utf-8")
    episodes = mine_runs(list(SEED_RUNS), root, Path("skills") / "episodes")
    log(f"step 1: mined {len(episodes)} episodes "
        f"(verified successes: {sum(1 for e in episodes if e['verified'])})")

    # -- 2. governed dataset -------------------------------------------------------
    try:
        build_dataset(name="ds-coder-demo", episodes=episodes,
                      policy=BuildPolicy(role=ROLE))
        log("step 2: CONSENT-LESS BUILD PASSED?! governance broken")
        return 1
    except DatasetBuildError as err:
        log(f"step 2a: consent-less build refused: {err}")

    suite_path = Path("evals/suites/frozen/python-micro.json")
    raw_suite = suite_path.read_text(encoding="utf-8-sig")
    import hashlib

    suite_sha = hashlib.sha256(raw_suite.encode()).hexdigest()
    suite_cases = json.loads(raw_suite)["cases"]
    manifest, records = build_dataset(
        name="ds-coder-demo", episodes=episodes,
        suite_cases=suite_cases, suite_sha256=suite_sha,
        policy=BuildPolicy(role=ROLE, consent=True, consent_by="owner",
                           project_id="default",
                           before="2026-09-01T00:00:00+00:00"),
        redactor=Redactor())
    log(f"step 2b: consented build -> {manifest.record_count} record(s), "
        f"excluded: {manifest.excluded_unverified} unverified, "
        f"{manifest.excluded_project} other-project, "
        f"{manifest.excluded_time_window} after-cutoff, "
        f"{manifest.excluded_decontaminated} suite-overlapping "
        f"(preference pairs: {manifest.preference_pairs})")
    data_path = d.datasets.register(manifest, records)
    ok = d.datasets.verify(manifest.name)
    log(f"step 2c: registered {data_path.name}; sha verification: {ok}")
    if not ok:
        return 1
    body = Path(data_path).read_text(encoding="utf-8")
    Path(data_path).write_text(body.replace("greeting", "GREETING-TAMPERED"),
                               encoding="utf-8")
    tamper_ok = d.datasets.verify(manifest.name)
    log(f"step 2d: tampered dataset verifies: {tamper_ok} (must be False)")
    Path(data_path).write_text(body, encoding="utf-8")

    # -- 3. registries + adapter build -----------------------------------------------
    d.tokenizers.upsert(TokenizerRecord(
        id="tok-qwen2", family="qwen2", chat_template_sha256="sha256:tpl-qwen2"))
    d.base_models.upsert(BaseModelRecord(
        id="qwen-2.5-coder-7b", provider="ollama", model="qwen2.5-coder:7b",
        license="apache-2.0", approved=True, tokenizer="tok-qwen2"))
    d.trainers.upsert(TrainerRecord(
        id="lora-sft-v1", methods=["sft", "distill"], backend="deterministic",
        version="0.1", available=True))
    d.evaluations.upsert(EvaluationRecord(
        id="python-micro", suite_path=str(suite_path),
        frozen_sha256=suite_sha, grader_calibrated=False))
    d.serving.upsert(ServingRecord(
        id="coder-lora-local", provider="ollama", model=TUNED_MODEL_NAME,
        adapter_ref="(built below)"))

    cand = AdapterCandidate(
        name="coder-lora-sft-demo", role=ROLE, dataset_name=manifest.name,
        method="sft", trainer_id="lora-sft-v1",
        base_model_id="qwen-2.5-coder-7b", backend="deterministic",
        base_route={"provider": "zen", "model": BASE_MODEL_NAME},
        candidate_route={"provider": "ollama", "model": TUNED_MODEL_NAME})
    problems = builder.precheck(cand)
    if problems:
        log(f"candidate pre-check REJECTED: {problems}")
        return 1
    m1 = builder.build(cand, seed=13)
    m2 = builder.build(cand, seed=13)
    log(f"step 3a: built '{m1.artifact_ref}' "
        f"(method={m1.method}, backend={m1.backend}); "
        f"rebuild reproduces: {m1.artifact_sha256 == m2.artifact_sha256}")
    cand.artifact_ref = m1.artifact_ref
    cand.build_manifest = m1.to_dict()

    dpo_cand = AdapterCandidate(
        name="coder-dpo-demo", role=ROLE, dataset_name=manifest.name,
        method="dpo", trainer_id="lora-sft-v1",
        base_model_id="qwen-2.5-coder-7b", backend="deterministic",
        base_route=cand.base_route, candidate_route=cand.candidate_route)
    dpo_problems = builder.precheck(dpo_cand)
    log(f"step 3b: DPO without preference pairs refused: "
        f"{[p for p in dpo_problems if 'preference' in p]}")
    d.adapters.save(cand)

    # -- 4. champion/challenger on the frozen suite ------------------------------------
    pipe = tuning_pipeline(settings, Path("config/models"))
    comparison = await pipe.compare(cand, suite_path)
    cand.eval = comparison
    cand.status = "review"
    d.adapters.save(cand)
    log(f"step 4: champion  splits {json.dumps(comparison['champion']['splits'])}")
    log(f"        challenger splits {json.dumps(comparison['challenger']['splits'])}")

    ds_rec = d.datasets.load(manifest.name)
    gate_ok, reasons = pipe.gate(cand, comparison,
                                 dataset_sha_ok=d.datasets.verify(ds_rec.name),
                                 decontaminated=bool(
                                     ds_rec.decontaminate_against_suite_sha256
                                     and ds_rec.decontaminate_against_suite_sha256
                                     == comparison.get("suite_sha256")))
    if not gate_ok:
        log(f"GATE REJECTED the uplift candidate (unexpected): {reasons}")
        return 1

    # -- 5. promotion: approval required, then canary -------------------------------------
    no_approval = await pipe.promote_with_canary(
        role=ROLE, candidate_name=cand.name,
        tuned_route=cand.candidate_route,
        regression_cases=[], suite_path=suite_path,
        approved_by=None, baseline_route=cand.base_route)
    log(f"step 5a: promotion without approval -> promoted={no_approval['promoted']}")

    from sia.core.eval_suite import EvalCase

    regression_cases = [EvalCase.from_dict(c) for c in suite_cases
                        if c["split"] == "regression"]
    outcome = await pipe.promote_with_canary(
        role=ROLE, candidate_name=cand.name,
        tuned_route=cand.candidate_route,
        regression_cases=regression_cases, suite_path=suite_path,
        approved_by="owner", baseline_route=cand.base_route)
    log(f"step 5b: approved promotion -> promoted={outcome['promoted']}, "
        f"canary={outcome['canary']}")
    if not outcome["promoted"]:
        return 1
    serving_now = ActivePolicyStore().get(ROLE)
    log(f"step 5c: SERVING {ROLE}: "
        f"{serving_now['active_route']['provider']}/"
        f"{serving_now['active_route']['model']} "
        f"(fallback {serving_now['fallback_route']['model']})")

    # -- 6a. rollback -----------------------------------------------------------------------
    rolled = ActivePolicyStore().rollback(ROLE)
    after = ActivePolicyStore().get(ROLE)
    log(f"step 6a: rollback restored baseline: active entry removed={after is None}, "
        f"fallback was {rolled['fallback_route']['model']}")
    cand.status = "rolled_back"
    d.adapters.save(cand)

    # -- 6b. the NO-GO path: overfit challenger regresses out-of-domain ----------------------
    nogo = AdapterCandidate(
        name="coder-overfit-nogo", role=ROLE, dataset_name=manifest.name,
        method="sft", trainer_id="lora-sft-v1",
        base_model_id="qwen-2.5-coder-7b", backend="deterministic",
        base_route=cand.base_route,
        candidate_route={"provider": "ollama", "model": NOGO_MODEL_NAME})
    nogo_comparison = await pipe.compare(nogo, suite_path)
    nogo.eval = nogo_comparison
    nogo.status = "review"
    d.adapters.save(nogo)
    log(f"        no-go challenger splits "
        f"{json.dumps(nogo_comparison['challenger']['splits'])}")
    nogo_ok, nogo_reasons = pipe.gate(
        nogo, nogo_comparison, dataset_sha_ok=True, decontaminated=True)
    nogo.status = "rejected" if not nogo_ok else "review"
    nogo.build_manifest["gate_reasons"] = nogo_reasons
    d.adapters.save(nogo)
    still_active = ActivePolicyStore().get(ROLE)
    log(f"step 6b: NO-GO candidate rejected={not nogo_ok}; "
        f"reasons={nogo_reasons}")

    # -- 7. protected evaluator over the durable tuning evidence -------------------
    checker = Path("evals/fixtures/F005-fine-tuned-role-models/workspace/"
                   "check_tuning_evidence.py")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(checker), "config/models",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    tail = (out.decode().strip().splitlines() or [""])[-1] or err.decode().strip()
    log(f"step 7: protected evidence audit -> exit {proc.returncode} ({tail})")

    log(f"final: pipeline operational, no tuned route serving "
        f"(active entries: {still_active is not None})")
    return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
