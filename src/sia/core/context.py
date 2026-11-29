"""Bounded context compiler (Stage 2).

Assembles the model-visible context for a work order from structured inputs -
goal, work order, repository map, approved skills, and recent evidence - under a
hard character budget. Deterministic: same inputs produce the same context.

Replaces unbounded session replay as the source of model context.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import zip_longest


def _repository_map(paths: list[str], *, budget_chars: int = 2500) -> str:
    """A directory-balanced sample of the workspace, within a character budget.

    WP-07A. The previous implementation took ``paths[:200]`` and clipped the
    result. On a real repository that is worthless: sorted order fills the whole
    budget from whatever happens to sort first, so a 432-file checkout produced a
    map covering ``.claude`` through ``config`` in which ``src/``, ``server/``,
    ``tests/`` and ``docs/`` did not appear at all. A coder asked to modify
    ``server/main.py`` could not see that the file existed.

    Round-robins across top-level groups instead, so every area of the tree is
    represented, and says what was elided rather than truncating silently.
    Deterministic: the same input always produces the same map.
    """
    if not paths:
        return ""

    groups: dict[str, list[str]] = {}
    for path in paths:
        key = path.split("/")[0] + "/" if "/" in path else "(root)"
        groups.setdefault(key, []).append(path)
    for bucket in groups.values():
        bucket.sort()

    order = sorted(groups)
    interleaved = [
        path
        for row in zip_longest(*(groups[key] for key in order))
        for path in row
        if path is not None
    ]

    chosen: list[str] = []
    used = 0
    for path in interleaved:
        if used + len(path) + 1 > budget_chars:
            break
        chosen.append(path)
        used += len(path) + 1

    chosen.sort()
    omitted = len(paths) - len(chosen)
    if omitted <= 0:
        return "\n".join(chosen)

    shown: dict[str, int] = {}
    for path in chosen:
        key = path.split("/")[0] + "/" if "/" in path else "(root)"
        shown[key] = shown.get(key, 0) + 1
    partial = ", ".join(
        f"{key} {shown.get(key, 0)}/{len(groups[key])}"
        for key in order
        if len(groups[key]) > shown.get(key, 0)
    )
    footer = f"... {omitted} more file(s) not listed"
    if partial:
        footer += f" - shown/total per directory: {partial}"
    return "\n".join([*chosen, footer])


@dataclass
class ContextSection:
    title: str
    body: str
    # Sections are trimmed in priority order when the budget overflows.
    priority: int = 0


@dataclass
class CompiledContext:
    text: str
    chars_used: int
    budget: int
    dropped_sections: list[str] = field(default_factory=list)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n...[truncated]"


def compile_context(
    *,
    goal: str,
    work_order_title: str,
    work_order_description: str = "",
    acceptance_criteria: list[str] | None = None,
    repo_files: list[str] | None = None,
    repo_slice: dict[str, str] | None = None,
    approved_skills: str = "",
    recent_evidence: str = "",
    human_requests: str = "",
    budget_chars: int = 12_000,
) -> CompiledContext:
    """Compile the four-part worker input 'Context' under a hard cap."""
    sections: list[ContextSection] = []

    sections.append(ContextSection(
        "GOAL", goal, priority=0,
    ))
    wo = f"Work order: {work_order_title}"
    if work_order_description:
        wo += f"\n{work_order_description}"
    criteria = acceptance_criteria or []
    if criteria:
        wo += "\n\nAcceptance criteria:\n" + "\n".join(f"- {c}" for c in criteria)
    sections.append(ContextSection("WORK ORDER", wo, priority=0))

    if repo_files:
        sections.append(ContextSection(
            "REPOSITORY MAP (files)", _repository_map(repo_files), priority=1,
        ))
    for path, head in sorted((repo_slice or {}).items()):
        sections.append(ContextSection(
            f"REPOSITORY SLICE: {path}", _clip(head, 1500), priority=1,
        ))

    if approved_skills.strip():
        sections.append(ContextSection(
            "APPROVED PLAYBOOKS (apply when relevant)",
            approved_skills, priority=2,
        ))
    if recent_evidence.strip():
        sections.append(ContextSection(
            "RECENT EVIDENCE", _clip(recent_evidence, 3000), priority=2,
        ))
    if human_requests.strip():
        sections.append(ContextSection(
            "HUMAN CHANGE REQUESTS (override stale criteria)",
            human_requests, priority=0,  # never drop operator intent
        ))

    header = "# COMPILED CONTEXT\n"
    used = len(header)
    dropped: list[str] = []

    # Priority 0 first, then ascending priorities; later same-priority keeps order.
    ordered = sorted(enumerate(sections), key=lambda t: (t[1].priority, t[0]))
    bodies: dict[int, str] = {}
    for idx, section in ordered:
        block = f"## {section.title}\n{section.body}\n"
        candidate_len = used + sum(len(bodies[i]) + 1 for i in bodies) + len(block)
        if candidate_len <= budget_chars:
            bodies[idx] = block
        else:
            trimmed = _clip(block, max(400, budget_chars - used - sum(len(bodies[i]) + 1 for i in bodies)))
            if trimmed and not trimmed.endswith("[truncated]") and len(trimmed) < len(block):
                bodies[idx] = trimmed
                used += len(trimmed) + 1
            dropped.append(section.title)

    # Reassemble in original order.
    parts = [bodies[idx] for idx in sorted(bodies)]
    text = header + "\n".join(parts)
    return CompiledContext(text=text, chars_used=len(text), budget=budget_chars,
                           dropped_sections=dropped)
