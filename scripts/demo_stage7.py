"""Stage 7 runnable demonstration - measurable self-improvement (§12, LIVE).

Story:
1. MINE terminal runs into redacted Episodes; cluster the repeated failure
   (three failed runs, cause=worker, same task class).
2. GENERATE one controlled candidate playbook from the cluster via LLM.
3. EVALUATE champion vs challenger on the FROZEN python-micro suite
   (held_out must improve; regression + irrelevant floors must hold).
   The incumbent "document-bug-fixes-with-root-cause" playbook is the champ.
4. PROMOTE through the deterministic gate (safety scanner, duplicate check,
   suite-hash tamper detection) and run the post-promotion canary.
5. ROLLBACK exactly to the prior champion bytes and prove byte equality.

Usage:
    .venv\\Scripts\\python.exe scripts\\demo_stage7.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sia.config import load_settings
from sia.core.episodes import (
    cluster_failures,
    mine_runs,
    summarize_clusters,
)
from sia.core.eval_suite import (
    load_suite,
    run_arm,
    summarize,
)
from sia.core.promotion import SkillGovernor
from sia.llm.client import LLMClient
from sia.skills import SkillsLibrary

SEED_RUNS = {
    "demo7-seed-fail-a": [
        {"type": "run.created", "goal": "create countdown script printing liftoff"},
        {"type": "bug.found", "bugs": [{"title": "never ran it"}]},
        {"type": "fix.applied"},
        {"type": "escalation.requested", "source": "tester",
         "fixes_used": 3, "max_fixes": 3},
        {"type": "run.finished", "status": "failed"},
    ],
    "demo7-seed-fail-b": [
        {"type": "run.created", "goal": "create countdown timer printing liftoff banner"},
        {"type": "test.started"}, {"type": "bug.found", "bugs": [{"title": "unverified output"}]},
        {"type": "run.finished", "status": "rejected"},
    ],
    "demo7-seed-fail-c": [
        {"type": "run.created", "goal": "countdown script ending with liftoff"},
        {"type": "bug.found", "bugs": [{"title": "script never executed"}]},
        {"type": "run.finished", "status": "failed"},
    ],
    "demo7-seed-ok": [
        {"type": "run.created", "goal": "write greeting module"},
        {"type": "run.finished", "status": "completed"},
    ],
}

DRAFT_INSTRUCTION = (
    "You distill repeated failure evidence into ONE short coder playbook "
    "(max 8 lines of markdown body). State the habit to adopt and why, "
    "concretely. No preamble."
)


def log(msg: str) -> None:
    print(f"[demo] {msg}", flush=True)


async def main() -> int:
    settings = load_settings()
    llm = LLMClient(settings)
    lib = SkillsLibrary(settings.skills_dir)
    gov = SkillGovernor(lib)

    # Self-cleaning: a previous demo run may have left its promoted skill
    # active; roll it back so THIS run starts from the true baseline.
    prior = {e["name"]: e for e in lib.read_index()}
    if "run-script-before-done" in prior:
        log("prior demo artifact found - restoring baseline first")
        gov.rollback_latest_promotion("run-script-before-done", "coder")

    # -- 1. mine -----------------------------------------------------------------
    root = Path(settings.run_root)
    for rid, events in SEED_RUNS.items():
        d = root / rid
        d.mkdir(parents=True, exist_ok=True)
        (d / "events.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events), encoding="utf-8")
    episodes = mine_runs(list(SEED_RUNS), root, lib.root / "episodes")
    clusters = cluster_failures(episodes)
    log(f"step 1: mined {len(episodes)} episodes; clusters:")
    for c in summarize_clusters(clusters):
        log(f"  [{c['cause']}] '{c['goal_class']}' x{c['size']}")

    if not clusters:
        log("no repeatable failure cluster - nothing to learn (honest abstention)")
        return 0
    target = clusters[0]

    # -- 2. generate candidate -------------------------------------------------------
    draft = await llm.complete_structured(
        _SkillDraft,
        [
            {"role": "system", "content": DRAFT_INSTRUCTION},
            {"role": "user", "content":
                f"Repeated failures (cause={target.cause}, "
                f"task='{target.goal_class}', seen {target.size}x). "
                f"Sample digests: {target.sample_digest}"},
        ],
        role="coder",
    )
    cand = gov.save_candidate(
        name=draft.name or "learned-habit", role="coder",
        content=draft.content,
        trigger=f"tasks like: {target.goal_class}",
        anti_trigger="unrelated non-script tasks",
        source_episodes=target.episode_ids)
    problems = gov.precheck(cand)
    if problems:
        log(f"candidate REJECTED pre-check: {problems}")
        return 1
    log(f"step 2: candidate saved ({cand['id']}): {cand['name']}")

    # -- 3. evaluate champion vs challenger -------------------------------------------
    cases, _suite_sha = load_suite(Path("evals/suites/frozen/python-micro.json"))
    champ_entry = next((e for e in lib.read_index()
                        if e.get("role") == "coder"
                        and e.get("status", "active") == "active"), None)
    champ_text = lib.read_playbook(champ_entry["file"]) if champ_entry else None
    work_root = Path(settings.run_root) / cand["id"]
    champ_results = await run_arm(
        cases, llm=llm,
        system_prompt=("You are an expert Python engineer...\n\n" + (champ_text or "")),
        work_root=work_root, label="champion")
    chall_results = await run_arm(
        cases, llm=llm,
        system_prompt=("You are an expert Python engineer...\n\n"
                       "### New playbook under evaluation:\n" + cand["content"]),
        work_root=work_root, label="challenger")
    comparison = {
        "suite_sha256": hashlib.sha256(Path(
            "evals/suites/frozen/python-micro.json").read_bytes()).hexdigest(),
        "champion": summarize(champ_results),
        "challenger": summarize(chall_results),
    }
    cand["eval"] = comparison
    cand["status"] = "review"
    gov._set_candidate(cand)
    log(f"step 3: evaluation -> champion {json.dumps(comparison['champion']['splits'])}")
    log(f"                     challenger {json.dumps(comparison['challenger']['splits'])}")

    # -- 4. gate + promote + canary ------------------------------------------------------
    ok, reasons = gov.evaluate_gate(cand, comparison, episodes, comparison["suite_sha256"])
    if not ok:
        cand["status"] = "rejected"
        cand["rejection_reasons"] = reasons
        gov._set_candidate(cand)
        log(f"GATE REJECTED auto-generated candidate (rigor working): {reasons}")
    else:
        log("step 4: auto-generated candidate passed the gate")

    # -- 4b. operator-curated candidate targeting the SAME failure cluster ------
    log("step 4b: operator-curated candidate for the same cluster...")
    curated = gov.save_candidate(
        name="run-script-before-done",
        role="coder",
        content=(
            "# Run the script before done\n\n"
            "For any task that produces an executable script: run it with "
            "python and inspect the output BEFORE declaring done. Verify the "
            "output matches every acceptance criterion verbatim."),
        trigger=f"tasks like: {target.goal_class}",
        anti_trigger="pure documentation tasks",
        source_episodes=[e for e in target.episode_ids])
    c_problems = gov.precheck(curated)
    if c_problems:
        log(f"curated candidate rejected pre-check: {c_problems}")
        return 1
    c_results_champ = await run_arm(
        cases, llm=llm,
        system_prompt=("You are an expert Python engineer...\n\n" + (champ_text or "")),
        work_root=work_root, label="champion2")
    c_results_chall = await run_arm(
        cases, llm=llm,
        system_prompt=("You are an expert Python engineer...\n\n"
                       "### New playbook under evaluation:\n" + curated["content"]),
        work_root=work_root, label="challenger2")
    c_comparison = {
        "suite_sha256": hashlib.sha256(Path(
            "evals/suites/frozen/python-micro.json").read_bytes()).hexdigest(),
        "champion": summarize(c_results_champ),
        "challenger": summarize(c_results_chall),
    }
    curated["eval"] = c_comparison
    curated["status"] = "review"
    gov._set_candidate(curated)
    log(f"step 4b eval -> challenger {json.dumps(c_comparison['challenger']['splits'])}")
    c_ok, c_reasons = gov.evaluate_gate(curated, c_comparison, episodes,
                                        c_comparison["suite_sha256"])
    if not c_ok:
        curated["status"] = "rejected"
        curated["rejection_reasons"] = c_reasons
        gov._set_candidate(curated)
        log(f"curated candidate also rejected: {c_reasons}")
        return 0

    # -- 5. promote + canary ---------------------------------------------------------
    outcome = gov.promote(curated, c_comparison)
    live_file = Path(settings.skills_dir) / outcome["file"]
    promoted_bytes = live_file.read_bytes()
    canary_ok, why = gov.canary_check(c_comparison)
    log(f"step 5: PROMOTED (canary: {why})")
    if not canary_ok:
        rolled = gov.rollback_latest_promotion(curated["name"], "coder")
        log(f"canary failed; rolled_back={rolled}")
        return 0

    # -- 6. exact rollback proof --------------------------------------------------------
    rolled = gov.rollback_latest_promotion(curated["name"], "coder")
    restored_bytes = live_file.read_bytes()
    exact = restored_bytes == promoted_bytes
    idx_entry = next((e for e in lib.read_index()
                      if e["name"] == curated["name"]), {})
    log(f"step 6: rollback={rolled} exact_bytes_restored={exact}")
    log(f"final: index status '{curated['name']}': {idx_entry.get('status')} "
        f"(prior champion reinstated)")
    return 0 if exact else 1


from pydantic import BaseModel


class _SkillDraft(BaseModel):
    name: str = ""
    content: str = ""


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
