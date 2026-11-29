"""FixRouter: decides where a FixProposal goes.

Stage 2 policy: a bug found in subtask X goes back to the SAME subtask's coder
session (context continuity - the coder already knows why it wrote the code that way).
Later stages extend this to pick coders by file ownership across subtasks.
"""

from __future__ import annotations

from sia.schemas import FixProposal, TestReport


def format_fix_request(report: TestReport, proposal: FixProposal) -> str:
    """The message appended to the coder's session for a fix round."""
    bugs = "\n".join(f"- {b.title}: {b.details}" for b in report.bugs) or report.summary
    return (
        "TEST FAILURE - your work needs fixing.\n\n"
        f"Failing checks:\n{bugs}\n\n"
        f"Debugger's root cause analysis:\n{proposal.root_cause}\n\n"
        f"Required fix (apply it now):\n{proposal.fix_spec}\n\n"
        "Use tools to apply the fix and re-run the failing check to confirm, then set done=true."
    )
