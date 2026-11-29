"""Registries for fine-tuning artifacts (PHASE_2_PLAN.md §13): datasets,
base models, tokenizers, trainers, adapters (candidates), serving endpoints,
evaluations, and the active model-policy store.

YAML under config/models/, mirroring the teams/connectors registries. Every
registry here has a deterministic consumer: the AdapterBuilder validates
base-model approval/licensing, tokenizer compatibility and trainer method
availability before any build; the promotion pipeline resolves serving
records into routes; the gate reads grader calibration for RL methods.

Model-policy candidates reuse the governed lifecycle: a policy is only
ACTIVE after passing comparison + canary + explicit operator approval; the
ACTIVE route is what the runtime applies, and the previous bundle is
snapshotted for instant fallback/rollback.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, TypeVar

import yaml

MODELS_DIR = Path("config/models")


def datetime_str() -> str:
    return datetime.now(UTC).isoformat()


def models_dir() -> Path:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    return MODELS_DIR


T = TypeVar("T")


class _YamlListRegistry:
    """Shared YAML persistence for registry files of the shape:

    <key>:
      - id: ...
        field: ...

    Subclasses set FILENAME, KEY and ITEM_CLASS. Corrupt or unknown-field
    entries are skipped loudly rather than crashing every consumer.
    """

    FILENAME: ClassVar[str]
    KEY: ClassVar[str]
    ITEM_CLASS: ClassVar[type]
    ID_ATTR: ClassVar[str] = "id"

    def __init__(self, root: Path | None = None) -> None:
        self.path = (root or models_dir()) / self.FILENAME
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8-sig")) or {}
        return list(raw.get(self.KEY) or [])

    def _write(self, items: list[dict]) -> None:
        self.path.write_text(
            yaml.safe_dump({self.KEY: items}, sort_keys=False),
            encoding="utf-8")

    def _coerce(self, d: dict) -> Any | None:
        names = {f.name for f in fields(self.ITEM_CLASS)}
        filtered = {k: v for k, v in d.items() if k in names}
        try:
            return self.ITEM_CLASS(**filtered)
        except TypeError as err:
            print(f"[tuning] skipping malformed {self.KEY} entry: {err}")
            return None

    def all(self) -> list[Any]:
        out = []
        for d in self._load():
            item = self._coerce(d)
            if item is not None:
                out.append(item)
        return out

    def get(self, item_id: str) -> Any | None:
        return next((i for i in self.all()
                     if getattr(i, self.ID_ATTR) == item_id), None)

    def upsert(self, item: Any) -> None:
        key = getattr(item, self.ID_ATTR)
        items = [d for d in self._load() if d.get(self.ID_ATTR) != key]
        items.append(item.to_dict() if hasattr(item, "to_dict")
                     else dict(item.__dict__))
        self._write(items)


# -- datasets -----------------------------------------------------------------


@dataclass
class DatasetRecord:
    name: str
    role: str
    sha256: str
    record_count: int
    license: str
    consent_by: str
    path: str = ""
    created_at: str = ""
    project_id: str | None = None
    time_cutoff: str | None = None
    preference_pairs: int = 0
    decontaminate_against_suite_sha256: str | None = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class DatasetRegistry(_YamlListRegistry):
    FILENAME = "datasets.yaml"
    KEY = "datasets"
    ITEM_CLASS = DatasetRecord
    ID_ATTR = "name"   # datasets are keyed by name, not id

    def __init__(self, root: Path | None = None,
                 storage_root: Path | None = None) -> None:
        super().__init__(root)
        self.storage_root = storage_root or (models_dir() / "datasets")

    def register(self, manifest: Any, records: list[dict],
                 *, storage_root: Path | None = None) -> Path:
        safe = "".join(c for c in manifest.name if c.isalnum() or c in "-_") or "ds"
        store = storage_root or self.storage_root
        data_path = store / f"{safe}.jsonl"
        data_path.parent.mkdir(parents=True, exist_ok=True)
        with data_path.open("w", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
        rec = DatasetRecord(
            name=safe, role=manifest.role, sha256=manifest.sha256,
            record_count=manifest.record_count, license=manifest.license,
            consent_by=manifest.consent_by,
            path=str(data_path), created_at=manifest.created_at,
            project_id=getattr(manifest, "project_id", None),
            time_cutoff=getattr(manifest, "time_cutoff", None),
            preference_pairs=int(getattr(manifest, "preference_pairs", 0) or 0),
            decontaminate_against_suite_sha256=getattr(
                manifest, "decontaminate_against_suite_sha256", None),
        )
        self.upsert(rec)
        return data_path

    def load(self, name: str) -> DatasetRecord | None:
        return next((r for r in self.all() if r.name == name), None)

    def verify(self, name: str) -> bool:
        """Reproducibility check: rebuild the canonical body from the stored
        JSONL and compare against the recorded sha256."""
        rec = self.load(name)
        if rec is None or not Path(rec.path).exists():
            return False
        records = [json.loads(ln) for ln in
                   Path(rec.path).read_text(encoding="utf-8").splitlines()
                   if ln.strip()]
        body = json.dumps({"role": rec.role, "license": rec.license,
                           "records": records},
                          sort_keys=True, ensure_ascii=False).encode()
        return ("sha256:" + hashlib.sha256(body).hexdigest()) == rec.sha256


# -- base models + tokenizers ---------------------------------------------------


@dataclass
class BaseModelRecord:
    id: str
    provider: str
    model: str
    license: str = "unknown"
    approved: bool = False          # owner cleared licensing/usage consent
    tokenizer: str = ""             # TokenizerRecord id
    context_window: int = 8192
    notes: str = ""

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class BaseModelRegistry(_YamlListRegistry):
    FILENAME = "base_models.yaml"
    KEY = "base_models"
    ITEM_CLASS = BaseModelRecord


@dataclass
class TokenizerRecord:
    id: str
    family: str                      # e.g. qwen2, llama3 - must match the base model
    chat_template_sha256: str = ""   # pinned template hash for reproducible builds
    vocab_size: int = 0

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class TokenizerRegistry(_YamlListRegistry):
    FILENAME = "tokenizers.yaml"
    KEY = "tokenizers"
    ITEM_CLASS = TokenizerRecord


# -- trainers --------------------------------------------------------------------


@dataclass
class TrainerRecord:
    id: str
    methods: list[str] = field(default_factory=list)  # sft|dpo|rl|distill subset
    backend: str = "none"       # none|deterministic|peft|llamafactory|openai-endpoint
    version: str = ""
    available: bool = True      # probed environment availability
    notes: str = ""

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class TrainerRegistry(_YamlListRegistry):
    FILENAME = "trainers.yaml"
    KEY = "trainers"
    ITEM_CLASS = TrainerRecord


# -- adapter candidates ----------------------------------------------------------


@dataclass
class AdapterCandidate:
    name: str
    role: str
    base_route: dict            # current production route (provider/model/route)
    candidate_route: dict       # proposed tuned-model route
    dataset_name: str
    backend: str = "none"       # none|deterministic|peft|llamafactory|openai-endpoint
    method: str = "sft"         # sft|dpo|rl|distill
    trainer_id: str = ""
    base_model_id: str = ""
    artifact_ref: str = ""      # adapter id/path at the serving endpoint
    build_manifest: dict = field(default_factory=dict)
    approved_by: str = ""       # operator approval recorded BEFORE promotion
    status: str = "candidate"   # candidate|review|active|rejected|rolled_back
    eval: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class AdapterRegistry(_YamlListRegistry):
    FILENAME = "candidates-index.yaml"
    KEY = "candidates"
    ITEM_CLASS = AdapterCandidate
    ID_ATTR = "name"   # candidates are keyed by name

    def __init__(self, root: Path | None = None) -> None:
        super().__init__(root)
        self.dir = (root or models_dir()) / "candidates"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _cand_path(self, name: str) -> Path:
        return self.dir / f"{name}.yaml"

    def save(self, cand: AdapterCandidate) -> Path:
        p = self._cand_path(cand.name)
        p.write_text(yaml.safe_dump(cand.to_dict(), sort_keys=False),
                     encoding="utf-8")
        self.upsert(cand)   # keep the flat index in sync for listings
        return p

    def load(self, name: str) -> AdapterCandidate | None:
        p = self._cand_path(name)
        if not p.exists():
            return None
        d = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        return self._coerce(d)

    def list(self, status: str | None = None) -> list[AdapterCandidate]:
        out = []
        for p in sorted(self.dir.glob("*.yaml")):
            try:
                d = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
                c = self._coerce(d)
            except Exception as err:  # noqa: BLE001 - skip broken files loudly
                print(f"[tuning] skipping malformed candidate file {p.name}: {err}")
                continue
            if c is not None and (status is None or c.status == status):
                out.append(c)
        return out


# -- serving ---------------------------------------------------------------------


@dataclass
class ServingRecord:
    id: str
    provider: str
    model: str                  # served adapter/model name at the endpoint
    adapter_ref: str = ""
    fallback_route: dict = field(default_factory=dict)
    notes: str = ""

    def to_route(self) -> dict:
        route = {"provider": self.provider, "model": self.model}
        if self.adapter_ref:
            route["adapter_ref"] = self.adapter_ref
        return route

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class ServingRegistry(_YamlListRegistry):
    FILENAME = "serving.yaml"
    KEY = "serving"
    ITEM_CLASS = ServingRecord


# -- evaluations (grader calibration evidence) -------------------------------------


@dataclass
class EvaluationRecord:
    id: str
    suite_path: str
    frozen_sha256: str = ""
    grader_calibrated: bool = False   # calibrated against human judgments
    calibration_agreement: float = 0.0
    notes: str = ""

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class EvaluationRegistry(_YamlListRegistry):
    FILENAME = "evaluations.yaml"
    KEY = "evaluations"
    ITEM_CLASS = EvaluationRecord


# -- active model policies ---------------------------------------------------------


class ActivePolicyStore:
    """The currently-applied tuned routes per role, with instant-fallback
    snapshots. File: config/models/active.json."""

    def __init__(self, root: Path | None = None) -> None:
        self.path = (root or models_dir()) / "active.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8-sig"))

    def get(self, role: str) -> dict | None:
        return self._read().get(role)

    def apply(self, role: str, route: dict, *, fallback_route: dict,
              candidate_name: str) -> dict:
        """Apply `route` as the role's tuned policy. `fallback_route` MUST be
        the route to restore on rollback - callers pass the PREVIOUS active
        production route (or the plain baseline when none existed)."""
        data = self._read()
        prev = data.get(role)
        entry = {
            "active_route": route, "candidate_name": candidate_name,
            "fallback_route": fallback_route,
            "applied_at": datetime_str(),
        }
        if prev:
            entry["previous"] = prev
        data[role] = entry
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return entry

    def rollback(self, role: str) -> dict | None:
        data = self._read()
        entry = data.get(role)
        if not entry:
            return None
        fb = entry.get("fallback_route")
        if entry.get("previous"):
            data[role] = {**entry["previous"],
                          "rolled_back_at": datetime_str(),
                          "rolled_back_from": entry["candidate_name"]}
        else:
            data.pop(role, None)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return {"fallback_route": fb}
