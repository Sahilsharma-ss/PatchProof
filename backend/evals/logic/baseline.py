"""
The baseline of the evaluation (docs/30 §L4-B): the same model, given only the unified diff, in one call, no investigation
tools. It answers the question whether the Logic Agent's retrieval loop is worth its cost.

Fair comparison: the same review criteria (the Logic Agent's own "What to look for / What NOT to report" sections), the same
`submit_review` schema, the same evidence check against what it was shown (here: the diff hunks), and afterwards the same L3
validation at the pins, through the same orchestrator and usage limits.
"""
from __future__ import annotations

import secrets

from app.agents.core.contracts import AgentOutcome, AgentRunContext, RunStatus
from app.agents.llm.base import StopReason, ToolResult, ToolSpec
from app.agents.logic.evidence import SeenSources, review_submission
from app.agents.logic.prompts import NUDGE_SUBMIT, SYSTEM_PROMPT
from app.agents.logic.schemas import SUBMIT_SCHEMA

PROMPT_VERSION = "diff-baseline-v1"
_CRITERIA = SYSTEM_PROMPT.split("## How to work")[0]
SYSTEM = (_CRITERIA.replace("You are the Logic Agent of PatchProof, an automated pull request reviewer.",
                            "You are an automated pull request reviewer.")
          + "## How to work\nYou are given only the unified diff of the pull request. You cannot read any other code. Call "
            "`submit_review` exactly once with your findings (possibly none) and a short summary. Evidence quotes must be "
            "copied from the diff lines (without the leading +, - or space), with the line numbers of that side of the diff.\n")
SUBMIT = ToolSpec("submit_review", "Record your review. Call exactly once. findings may be empty.", SUBMIT_SCHEMA)


class DiffOnlyAgent:
    name = "DIFF_BASELINE"
    prompt_version = PROMPT_VERSION

    def __init__(self, diff: str, blocks: list[tuple[str, str, int, str]], max_turns: int = 2):
        self.diff, self.blocks, self.max_turns = diff, blocks, max_turns

    def run(self, ctx: AgentRunContext) -> AgentOutcome:
        seen = SeenSources()
        for version, path, start, text in self.blocks:
            seen.add(version, path, start, text)
        nonce = secrets.token_hex(8)
        session = ctx.llm.start_session(system=SYSTEM, tools=[SUBMIT])
        message = (f'<untrusted_repository_content nonce="{nonce}" kind="unified_diff">\n{self.diff}'
                   f'</untrusted_repository_content nonce="{nonce}">\n\nReview this diff for logic bugs, then call submit_review.')
        summary, accepted, rejected, turns = None, [], [], 0
        while turns < self.max_turns:
            turns += 1
            turn = session.send(message)
            if turn.stop == StopReason.REFUSAL:
                return self._outcome(RunStatus.INCOMPLETE, summary, accepted, rejected, seen, turns, "MODEL_REFUSAL")
            submits = [c for c in turn.tool_calls if c.name == "submit_review"]
            if submits:
                summary, accepted, rejected, problems = review_submission(submits[0].arguments, seen)
                if not problems:
                    return self._outcome(RunStatus.COMPLETED, summary, accepted, rejected, seen, turns)
                message = [ToolResult(c.id, "Not recorded: " + "; ".join(problems), is_error=True) for c in turn.tool_calls]
                continue
            message = [ToolResult(c.id, "Only submit_review is available.", is_error=True) for c in turn.tool_calls] \
                if turn.tool_calls else NUDGE_SUBMIT
        return self._outcome(RunStatus.INCOMPLETE, summary, accepted, rejected, seen, turns, "NO_SUBMIT")

    def _outcome(self, status, summary, accepted, rejected, seen, turns, reason=None) -> AgentOutcome:
        result = {"status_of_findings": "SUSPECTED", "summary": summary, "findings": [f.to_dict() for f in accepted],
                  "rejected_findings": [r.to_dict() for r in rejected], "seen": seen.spans(),
                  "investigation": {"turns": turns, "submissions": 1 if summary else 0, "tool_calls": 0, "executed": 0}}
        n = len(accepted)
        return AgentOutcome(status, reason=reason, result=result,
                            summary=f"{n} suspected logic issue{'s' if n != 1 else ''}" if summary is not None else None)
