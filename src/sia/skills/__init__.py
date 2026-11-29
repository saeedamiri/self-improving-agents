"""Skills library: the self-improving knowledge base.

Layout (git-versioned inside the project):
  skills/index.json                     registry of approved playbooks
  skills/playbooks/<role>/<slug>.md     approved playbook content
  skills/proposals/<id>.json            pending proposals awaiting human approval

Flow: run ends -> SkillManager distills an ExperienceReport into a proposal ->
human approves via dashboard/API -> proposal is written into playbooks/ and the
index -> future runs of the same role load matching playbooks at task start.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_MAX_CONTEXT_CHARS = 3500


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:60] or "skill"


class SkillsLibrary:
    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root else Path("skills")
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "playbooks").mkdir(exist_ok=True)
        (self.root / "proposals").mkdir(exist_ok=True)

    # -- index ---------------------------------------------------------------

    def _index_path(self) -> Path:
        return self.root / "index.json"

    def read_index(self) -> list[dict[str, Any]]:
        if not self._index_path().exists():
            return []
        try:
            return json.loads(self._index_path().read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError:
            return []

    def _write_index(self, entries: list[dict[str, Any]]) -> None:
        self._index_path().write_text(
            json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    # -- proposals -----------------------------------------------------------

    def save_proposal(self, proposal: dict[str, Any]) -> str:
        pid = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        proposal["id"] = pid
        proposal.setdefault("status", "pending")
        path = self.root / "proposals" / f"{pid}.json"
        path.write_text(json.dumps(proposal, indent=2, ensure_ascii=False), encoding="utf-8")
        return pid

    def list_proposals(self, status: str | None = None) -> list[dict[str, Any]]:
        out: list[dict] = []
        for p in sorted((self.root / "proposals").glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError:
                continue
            if status is None or data.get("status") == status:
                out.append(data)
        return out

    def get_proposal(self, proposal_id: str) -> dict | None:
        path = self.root / "proposals" / f"{proposal_id}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def set_proposal_status(self, proposal_id: str, status: str) -> bool:
        path = self.root / "proposals" / f"{proposal_id}.json"
        if not path.exists():
            return False
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        data["status"] = status
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return True

    # -- approved playbooks ----------------------------------------------------

    def apply_proposal(self, proposal_id: str) -> list[dict]:
        """Write approved skills into playbooks/, update index. Returns applied entries."""
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(f"proposal {proposal_id} not found")
        applied: list[dict] = []
        index = self.read_index()
        known = {e["file"] for e in index}
        for skill in proposal.get("skills", []):
            role_dir = self.root / "playbooks" / skill.get("role", "general")
            role_dir.mkdir(parents=True, exist_ok=True)
            filename = f"{_slugify(skill['name'])}.md"
            rel_path = str((role_dir / filename).relative_to(self.root)).replace("\\", "/")
            front_matter = (
                "---\n"
                f"name: {skill['name']}\n"
                f"role: {skill.get('role', 'general')}\n"
                f"tags: {', '.join(skill.get('tags', []))}\n"
                f"source_run: {proposal.get('run_id', '')}\n"
                f"created: {datetime.now(UTC).isoformat()}\n"
                "---\n\n"
            )
            (role_dir / filename).write_text(front_matter + skill.get("content", ""), encoding="utf-8")
            entry = {
                "name": skill["name"],
                "role": skill.get("role", "general"),
                "tags": skill.get("tags", []),
                "file": rel_path,
                "source_run": proposal.get("run_id", ""),
                "created": datetime.now(UTC).isoformat(),
            }
            if rel_path in known:
                index = [e for e in index if e["file"] != rel_path]
            index.append(entry)
            applied.append(entry)
        self._write_index(index)
        self.set_proposal_status(proposal_id, "approved")
        return applied

    def reject_proposal(self, proposal_id: str) -> bool:
        return self.set_proposal_status(proposal_id, "rejected")

    def read_playbook(self, rel_file: str) -> str | None:
        path = (self.root / rel_file).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            return None
        return path.read_text(encoding="utf-8-sig")

    # -- retrieval -------------------------------------------------------------

    def context_for_role(self, role: str, max_chars: int = _MAX_CONTEXT_CHARS) -> str:
        """Concatenate ACTIVE playbooks relevant to a role (its own + general),
        capped. Lifecycle-aware (Stage 7): deprecated skills and un-promoted
        candidates are never injected; entries without an explicit status are
        grandfathered as active (pre-Stage-7 champions)."""
        parts: list[str] = []
        used = 0
        for entry in self.read_index():
            if entry.get("role") not in (role, "general"):
                continue
            if entry.get("status", "active") != "active":
                continue
            content = self.read_playbook(entry["file"])
            if content is None:
                continue
            block = f"### Playbook: {entry['name']}\n{content}\n"
            if used + len(block) > max_chars:
                break
            parts.append(block)
            used += len(block)
        return "\n".join(parts)
