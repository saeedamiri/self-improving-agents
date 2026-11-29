"""Skills library + SkillManager unit tests."""

from pathlib import Path

from tests.fakes import FakeLLM

from sia.agents.skill_manager import SkillManagerAgent, build_run_digest
from sia.skills import SkillsLibrary


def _library(tmp_path: Path) -> SkillsLibrary:
    return SkillsLibrary(tmp_path / "skills")


def _proposal(skills: list[dict], run_id="run1") -> dict:
    return {"run_id": run_id, "rationale": "learned", "skills": skills}


def test_proposal_lifecycle(tmp_path):
    lib = _library(tmp_path)
    pid = lib.save_proposal(_proposal([
        {"name": "Verify Before Done", "role": "coder", "tags": ["testing"],
         "content": "# Always run the script\n- run it"},
    ]))
    assert pid
    pending = lib.list_proposals(status="pending")
    assert len(pending) == 1 and pending[0]["id"] == pid

    applied = lib.apply_proposal(pid)
    assert applied[0]["role"] == "coder"
    assert applied[0]["file"].startswith("playbooks/coder/")
    assert lib.list_proposals(status="pending") == []
    assert lib.get_proposal(pid)["status"] == "approved"

    entries = lib.read_index()
    assert len(entries) == 1
    content = lib.read_playbook(entries[0]["file"])
    assert content is not None and "Always run the script" in content


def test_apply_update_replaces_index_entry(tmp_path):
    lib = _library(tmp_path)
    p1 = lib.save_proposal(_proposal([
        {"name": "Guide", "role": "general", "content": "v1"}]))
    lib.apply_proposal(p1)
    p2 = lib.save_proposal(_proposal([
        {"action": "update", "existing_name": "Guide", "name": "Guide",
         "role": "general", "content": "v2 better"}]))
    lib.apply_proposal(p2)

    index = lib.read_index()
    assert len(index) == 1
    assert "v2 better" in lib.read_playbook(index[0]["file"])
    assert lib.read_playbook(index[0]["file"]).find("v2 better") != -1


def test_context_for_role_filters_and_caps(tmp_path):
    lib = _library(tmp_path)
    for name, role in [("A", "coder"), ("B", "tester"), ("C", "general")]:
        pid = lib.save_proposal(_proposal([
            {"name": name, "role": role, "content": f"playbook {name}"}]))
        lib.apply_proposal(pid)

    ctx = lib.context_for_role("coder")
    assert "playbook A" in ctx and "playbook C" in ctx and "playbook B" not in ctx

    capped = lib.context_for_role("general", max_chars=30)
    assert len(capped) <= 30 + 50  # cap plus one block header tolerance


def test_read_playbook_blocks_escape(tmp_path):
    lib = _library(tmp_path)
    assert lib.read_playbook("../../pyproject.toml") is None


async def test_skill_manager_proposes_from_digest(tmp_path):
    llm = FakeLLM([{
        "should_learn": True,
        "rationale": "criteria conflicts caused a wasted round",
        "skills": [{
            "name": "Rewrite criteria after human feedback",
            "role": "tester",
            "tags": ["feedback", "criteria"],
            "content": "When human feedback arrives, treat it as new criteria.",
        }],
    }])
    agent = SkillManagerAgent(llm, tools=None)  # no tools needed for single call
    proposal = await agent.propose({
        "goal": "build x", "status": "completed", "test_rounds": 2,
        "bugs_found": 1, "fixes_applied": 1,
        "human_feedback": "add DONE line",
    })
    assert proposal.should_learn
    assert proposal.skills[0].role == "tester"
    digest_text = build_run_digest({"goal": "g", "status": "completed", "test_rounds": 2,
                                    "bugs_found": 1, "fixes_applied": 0,
                                    "human_feedback": "fb"})
    assert "Human feedback during review: fb" in digest_text


async def test_skill_manager_can_abstain():
    llm = FakeLLM([{"should_learn": False, "rationale": "nothing generalizable", "skills": []}])
    agent = SkillManagerAgent(llm, tools=None)
    proposal = await agent.propose({"goal": "g", "status": "completed"})
    assert not proposal.should_learn and proposal.skills == []
