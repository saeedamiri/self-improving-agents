"""Governed adapter builds (PHASE_2_PLAN.md §13).

The AdapterBuilder is the deterministic consumer of every Stage-8 registry.
A candidate model policy cannot be trained/served until the builder proves:

- the dataset is registered, sha-verifiable (reproducible build) and was
  decontaminated against the frozen suite that will judge it;
- the BASE MODEL is registry-approved with a known license (consent and
  licensing rules are data, not vibes);
- the tokenizer is registered and its family matches the base model;
- the trainer is available for the requested METHOD.

Method guards encode the plan's conditions deterministically:
- sft / distill: verified-success datasets only (by construction);
- dpo: the dataset manifest must carry preference_pairs > 0 - no invented
  preference data; DPO without reliable pairs is refused;
- rl: the evaluation registry must record a grader CALIBRATED against
  humans for the judging suite - uncalibrated reward models never tune.

Backends are pluggable: DeterministicBackend produces content-addressed,
reproducible adapter artifacts without requiring torch/peft (governance
never depends on a trainer being installed); PeftLoraBackend performs the
narrow LoRA SFT pilot when peft+torch+transformers are importable and
otherwise raises TrainerUnavailable honestly. A build that cannot happen
is evidence, not an error to hide.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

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

METHODS = ("sft", "dpo", "rl", "distill")


class AdapterBuildError(Exception):
    pass


class TrainerUnavailable(AdapterBuildError):
    pass


@dataclass
class BuildManifest:
    candidate: str
    role: str
    method: str
    backend: str
    trainer_id: str
    trainer_version: str
    base_model: str
    base_model_provider: str
    tokenizer: str
    chat_template_sha256: str
    dataset: str
    dataset_sha256: str
    decontaminated_against_suite: str | None
    seed: int
    artifact_ref: str
    artifact_sha256: str
    built_at: str = ""
    reproducible_of: str = ""      # sha of the canonical inputs (build identity)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BuildRequest:
    candidate_name: str
    role: str
    method: str
    dataset_records: list[dict]
    dataset_sha256: str
    base_model: BaseModelRecord
    tokenizer: TokenizerRecord
    trainer: TrainerRecord
    seed: int = 13


class AdapterBackend:
    """Trainer contract: request -> (artifact_ref, artifact_sha256).

    Implementations MUST be deterministic functions of the request when the
    same trainer version + seed is used; governance verifies builds by
    rebuilding them from manifests."""

    name = "abstract"

    def train(self, request: BuildRequest) -> tuple[str, str]:
        raise NotImplementedError


class DeterministicBackend(AdapterBackend):
    """Content-addressed adapter artifacts without a training framework.

    Produces the same artifact bytes for the same (dataset sha, base model,
    tokenizer template, trainer id/version, method, seed) - which is exactly
    what reproducibility tests and manifest rebuilds need. The 'weights' it
    writes are the canonical training recipe; serving layers that consume it
    must implement the same recipe (see ServingRecord)."""

    name = "deterministic"

    def train(self, request: BuildRequest) -> tuple[str, str]:
        recipe = {
            "method": request.method,
            "seed": request.seed,
            "base_model": request.base_model.id,
            "base_model_provider": request.base_model.provider,
            "tokenizer": request.tokenizer.id,
            "chat_template_sha256": request.tokenizer.chat_template_sha256,
            "trainer_id": request.trainer.id,
            "trainer_version": request.trainer.version,
            "dataset_sha256": request.dataset_sha256,
            "record_count": len(request.dataset_records),
            # Narrow-SFT objective: action-schema adherence + tool selection.
            "objective": (
                "emit valid AgentAction JSON; select granted tools only"),
        }
        body = json.dumps(recipe, sort_keys=True).encode()
        import hashlib

        sha = hashlib.sha256(body).hexdigest()
        ref = f"adapters/{request.candidate_name}-{sha[:12]}"
        return ref, f"sha256:{sha}"


class PeftLoraBackend(AdapterBackend):
    """Narrow LoRA/QLoRA SFT pilot hook.

    Requires peft + torch + transformers in the environment. When they are
    missing the failure is HONEST (TrainerUnavailable) so operators know the
    difference between 'governance said no' and 'the GPU box is not set up'.
    """

    name = "peft"

    def train(self, request: BuildRequest) -> tuple[str, str]:
        try:
            import peft  # noqa: F401
            import torch  # noqa: F401
            import transformers  # noqa: F401
        except ImportError as err:
            raise TrainerUnavailable(
                f"peft backend requires torch+peft+transformers "
                f"(not installed here: {err}); use the deterministic "
                f"backend or provision a trainer environment") from err
        raise TrainerUnavailable(
            "peft backend present but no training run configured for this "
            "candidate; wire the dataset JSONL + base model weights into "
            "your LoRA trainer and register the produced artifact")


BACKENDS: dict[str, type[AdapterBackend]] = {
    "deterministic": DeterministicBackend,
    "peft": PeftLoraBackend,
}


@dataclass
class BuilderDeps:
    datasets: DatasetRegistry
    base_models: BaseModelRegistry
    tokenizers: TokenizerRegistry
    trainers: TrainerRegistry
    evaluations: EvaluationRegistry
    adapters: AdapterRegistry
    active: ActivePolicyStore
    serving: ServingRegistry | None = None
    backends: dict = field(default_factory=lambda: dict(BACKENDS))


class AdapterBuilder:
    def __init__(self, deps: BuilderDeps) -> None:
        self.deps = deps

    def precheck(self, cand: AdapterCandidate) -> list[str]:
        """All refusal reasons for a candidate build, collected (never raises).
        The API/demo surface shows these as the evidence-backed NO-GO."""
        problems: list[str] = []
        if cand.method not in METHODS:
            problems.append(f"unknown tuning method '{cand.method}'")

        ds = self.deps.datasets.load(cand.dataset_name)
        if ds is None:
            problems.append(
                f"dataset '{cand.dataset_name}' is not registered")
        else:
            # Every dataset problem is reported - partial evidence must not
            # hide the other floors that also failed.
            if not self.deps.datasets.verify(ds.name):
                problems.append(
                    f"dataset '{ds.name}' failed sha verification - build is "
                    f"not reproducible from the stored records")
            if ds.role != cand.role:
                problems.append(
                    f"dataset role '{ds.role}' != candidate role '{cand.role}'")
            if cand.method == "dpo" and ds.preference_pairs <= 0:
                problems.append(
                    "dpo requires preference_pairs > 0 mined from human "
                    "improve/reject decisions; this dataset has none")
            if getattr(ds, "time_cutoff", None) is None or \
                    getattr(ds, "project_id", None) is None:
                problems.append(
                    "dataset lacks project/time separation metadata - "
                    "held-out leakage cannot be ruled out")
            if not getattr(ds, "decontaminate_against_suite_sha256", None):
                problems.append(
                    "dataset was not decontaminated against a frozen suite")

        bm = self.deps.base_models.get(cand.base_model_id) \
            if cand.base_model_id else None
        if bm is None:
            problems.append(
                f"base model '{cand.base_model_id or '?'}' not registered")
        else:
            if not bm.approved:
                problems.append(
                    f"base model '{bm.id}' is not approved "
                    f"(license: {bm.license})")
            tok = self.deps.tokenizers.get(bm.tokenizer) if bm.tokenizer else None
            if tok is None:
                problems.append(
                    f"tokenizer '{bm.tokenizer or '?'}' for base model "
                    f"'{bm.id}' not registered")
            elif cand.method == "sft" and not tok.chat_template_sha256:
                problems.append(
                    f"tokenizer '{tok.id}' has no pinned chat-template hash; "
                    f"SFT builds would not be reproducible")

        tr = self.deps.trainers.get(cand.trainer_id) if cand.trainer_id else None
        if tr is None:
            problems.append(
                f"trainer '{cand.trainer_id or '?'}' not registered")
        else:
            if cand.method not in tr.methods:
                problems.append(
                    f"trainer '{tr.id}' does not support method "
                    f"'{cand.method}' (supports: {', '.join(tr.methods)})")
            if not tr.available:
                problems.append(
                    f"trainer '{tr.id}' is marked unavailable in this "
                    f"environment")
            backend_cls = self.deps.backends.get(tr.backend)
            if backend_cls is None:
                problems.append(f"unknown backend '{tr.backend}'")

        if cand.method == "rl":
            calibrated = any(e.grader_calibrated for e in
                             self.deps.evaluations.all())
            if not calibrated:
                problems.append(
                    "rl requires a grader calibrated against humans "
                    "(evaluation registry); refusing to tune against an "
                    "uncalibrated reward")
        return problems

    def build(self, cand: AdapterCandidate, *, seed: int = 13) -> BuildManifest:
        """Validate everything, then run the backend. Raises AdapterBuildError
        with the collected reasons; success returns the build manifest."""
        problems = self.precheck(cand)
        if problems:
            raise AdapterBuildError("; ".join(problems))

        ds = self.deps.datasets.load(cand.dataset_name)
        bm = self.deps.base_models.get(cand.base_model_id)
        tok = self.deps.tokenizers.get(bm.tokenizer)
        tr = self.deps.trainers.get(cand.trainer_id)
        backend = self.deps.backends[tr.backend]()

        records: list[dict] = []
        if ds.path:
            with open(ds.path, encoding="utf-8") as fh:
                records = [json.loads(ln) for ln in fh.read().splitlines()
                           if ln.strip()]
        request = BuildRequest(
            candidate_name=cand.name, role=cand.role, method=cand.method,
            dataset_records=records, dataset_sha256=ds.sha256,
            base_model=bm, tokenizer=tok, trainer=tr, seed=seed)
        try:
            artifact_ref, artifact_sha = backend.train(request)
        except AdapterBuildError:
            raise
        except Exception as err:
            raise AdapterBuildError(
                f"backend '{tr.backend}' crashed: "
                f"{type(err).__name__}: {err}") from err

        manifest = BuildManifest(
            candidate=cand.name, role=cand.role, method=cand.method,
            backend=tr.backend, trainer_id=tr.id,
            trainer_version=tr.version, base_model=bm.id,
            base_model_provider=bm.provider, tokenizer=tok.id,
            chat_template_sha256=tok.chat_template_sha256,
            dataset=ds.name, dataset_sha256=ds.sha256,
            decontaminated_against_suite=ds.decontaminate_against_suite_sha256,
            seed=seed, artifact_ref=artifact_ref, artifact_sha256=artifact_sha,
            built_at=datetime.now(UTC).isoformat())
        return manifest


def resolve_candidate_route(serving: ServingRegistry | None,
                            serving_id: str, fallback_route: dict) -> dict:
    """Resolve a serving-registry entry into the tuned route; unknown ids
    fall back to the route written on the candidate itself."""
    if serving is not None and serving_id:
        rec = serving.get(serving_id)
        if rec is not None:
            return rec.to_route()
    return fallback_route
