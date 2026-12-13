"""
The Security Agent: the Logic Agent's loop (same tools, limits, evidence checks, partial results) with a security prompt, a
security submit_review schema (attack path required) and two steps of its own before the loop:

    1. gate (gate.py, no model): a pull request that changes only documentation, styling, images, or comments/formatting in
       code is skipped. The run is COMPLETED with reason SKIPPED_NOT_SECURITY_RELEVANT, no findings and no LLM call.
    2. focus (focus.py, no model): pattern hits in the changed lines and sensitive file paths, plus the findings of agents that
       ran earlier in the review (ctx.prior), are added to the first message after the shared initial context.

Run it after the Logic Agent (`create_agents(["LOGIC", "SECURITY"])`) so earlier findings are known. Findings are SUSPECTED.
"""
from __future__ import annotations

from typing import Callable, Optional

from app.agents.core.contracts import AgentOutcome, AgentRunContext, RunStatus
from app.agents.logic.agent import LogicAgent
from app.agents.logic.evidence import review_submission
from app.agents.logic.profiles import V3

from . import prompts
from .focus import FocusHints, find_hints, render_focus, render_prior
from .gate import GateDecision, decide
from .schemas import SUBMIT_SPEC, build_security_finding, check_security_finding

SKIPPED = "SKIPPED_NOT_SECURITY_RELEVANT"


class SecurityAgent(LogicAgent):
    name = "SECURITY"
    prompt_version = prompts.PROMPT_VERSION
    system_prompt = prompts.SYSTEM_PROMPT
    finding_noun = "security issue"

    def __init__(self, *, gate: Callable = decide, **kw):
        # Tool behaviour of logic-v3 (no elision, folding or callee definitions) whatever LOGIC_AGENT_VERSION says: the
        # Security Agent was evaluated with it (docs/35); its prompt and schema are its own (class attributes below).
        kw.setdefault("profile", V3)
        super().__init__(**kw)
        self._gate = gate
        self._decision: Optional[GateDecision] = None
        self._focus: Optional[FocusHints] = None

    def run(self, ctx: AgentRunContext) -> AgentOutcome:
        self._decision = self._gate(ctx.initial_context, ctx.pinned)
        if self._decision.skip:
            summary = f"Skipped: {self._decision.reason}"
            return AgentOutcome(RunStatus.COMPLETED, reason=SKIPPED, summary=summary,
                                result={"skipped": True, "summary": summary, "gate": self._decision.to_dict()})
        self._focus = find_hints(ctx.initial_context)
        return super().run(ctx)

    # ------------------------------------------------------------------ what differs from the Logic Agent

    def _tool_specs(self, box) -> list:
        return [t for t in box.specs if t.name != "submit_review"] + [SUBMIT_SPEC]

    def _first_message(self, ctx: AgentRunContext, box) -> str:
        return prompts.first_message(ctx.initial_context.text, render_focus(self._focus or FocusHints()),
                                     render_prior(ctx.prior), box.nonce)

    def _review(self, args, seen):
        return review_submission(args, seen, check=check_security_finding, build=build_security_finding)

    def _result(self, st, box) -> dict:
        r = super()._result(st, box)
        r["gate"] = self._decision.to_dict() if self._decision else None
        r["focus"] = self._focus.stats() if self._focus else None
        return r
