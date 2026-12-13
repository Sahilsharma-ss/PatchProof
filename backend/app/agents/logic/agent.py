"""
The Logic Agent: a tool-using loop over one pinned pull request.

    first message = the shared initial context (L1), framed as untrusted content
    loop:  model turn
             tool calls      -> ToolBox.run_turn (validated, de-duplicated, counted, one pinned read) -> results
             submit_review   -> evidence check (evidence.review_submission): accepted -> done; problems -> told, may resubmit
             plain end       -> reminded once to submit; then INCOMPLETE (NO_RESULT)
             refusal         -> INCOMPLETE (MODEL_REFUSAL)
           before each turn: if a limit is close (soft budget) or the transcript is too large, tools are refused and the
           model is told to submit what it can support now, so the review ends with a result instead of being cut.

The model decides which tools to call and when it has enough; the loop only enforces limits and rules. Findings are always
SUSPECTED. The loop is shared: another agent (the Security Agent) subclasses LogicAgent and overrides only what differs, its
system prompt, first message, submit_review schema and submission check (`system_prompt`, `_first_message`, `_tool_specs`,
`_review`, `finding_noun`); the Logic Agent's own values are the defaults, so its behaviour is unchanged. Partial results (accepted findings, the investigation trace) are kept on every way out, including a budget stop
(BudgetExhausted.partial) and a moved pull request (StaleSnapshot.partial), which the orchestrator records.
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from app.agents.core.contracts import AgentOutcome, AgentRunContext, RunStatus
from app.agents.core.errors import AgentError
from app.agents.llm.base import LLMError, StopReason, ToolResult
from app.agents.usage.limits import Scope
from app.retrieval.errors import RetrievalError

from . import prompts
from .profiles import LogicProfile, get_profile
from .evidence import review_submission
from .tools import ToolBox

logger = logging.getLogger(__name__)

MAX_TURNS = 40
MAX_SUBMISSIONS = 3
MAX_REFUSED_TURNS = 2                 # turns in which the model asked for tools after being told to submit
MAX_CONTEXT_TOKENS = 150_000          # transcript size (estimated) after which no more tool results are added
SOFT_BUDGET = 0.15                    # when less than this share of a run / review limit is left, ask for the result


class _Clock:
    """Wall time of a run by phase (ms), to tell model time from everything around it (docs/34: in the first real review
    about 4 s per turn were neither model nor tool time). llm_send is the whole metered call: the limit checks, the
    reservation and the recording around the provider (database round trips when persisted) plus the provider itself;
    llm_provider_ms is what the provider reported (its HTTP time, retry waits included)."""

    def __init__(self):
        self.started = time.monotonic()
        self.ms: dict[str, int] = {}
        self.provider_ms = 0
        self.retry_wait_ms = 0

    @contextmanager
    def phase(self, name: str):
        t = time.monotonic()
        try:
            yield
        finally:
            self.ms[name] = self.ms.get(name, 0) + int((time.monotonic() - t) * 1000)

    def llm(self, turn) -> None:
        self.provider_ms += int(getattr(turn, "latency_ms", 0) or 0)
        self.retry_wait_ms += int(getattr(turn, "retry_wait_ms", 0) or 0)

    def as_dict(self, box=None) -> dict:
        total = int((time.monotonic() - self.started) * 1000)
        send = self.ms.get("llm_send", 0)
        out = {"total_ms": total, **self.ms, "llm_provider_ms": self.provider_ms, "llm_retry_wait_ms": self.retry_wait_ms,
               "llm_overhead_ms": max(send - self.provider_ms, 0)}      # retry waits are part of the provider's latency
        if box is not None:
            out["tool_exec_ms"] = sum(t.latency_ms or 0 for t in box.trace)
        out["other_ms"] = max(total - sum(v for k, v in self.ms.items()), 0)
        return out


@dataclass
class _State:
    turn: int = 0
    submissions: int = 0
    nudged_submit: bool = False
    refused_turns: int = 0
    final_mode: Optional[str] = None  # why tools are no longer run
    summary: Optional[str] = None
    findings: list = None
    rejected: list = None
    refusal: Optional[str] = None


def _low(guard) -> Optional[str]:
    """The first run / review limit with less than SOFT_BUDGET of it left, or with room for at most one more LLM call."""
    for scope in (Scope.RUN, Scope.REVIEW):
        ls, c = guard.limits.for_scope(scope), guard.consumed(scope)
        for dim, used, limit in (("tokens", c.tokens, ls.tokens), ("cost_usd", c.cost_usd, ls.cost_usd),
                                 ("tool_calls", c.tool_calls, ls.tool_calls), ("seconds", Decimal(str(guard.elapsed(scope))), ls.seconds)):
            if limit is not None and Decimal(str(limit)) - Decimal(str(used)) < Decimal(str(limit)) * Decimal(str(SOFT_BUDGET)):
                return f"{scope.value}_{dim}"
        if ls.llm_calls is not None and ls.llm_calls - c.llm_calls <= 1:
            return f"{scope.value}_llm_calls"
    return None


class LogicAgent:
    name = "LOGIC"
    finding_noun = "logic issue"

    # The version's prompt (profiles.py). A subclass (the Security Agent) sets plain class attributes of the same names,
    # which take precedence over these properties.
    @property
    def prompt_version(self) -> str:
        return self.profile.version

    @property
    def system_prompt(self) -> str:
        return self.profile.system_prompt

    # ------------------------------------------------------------------ what a subclass may override

    def _tool_specs(self, box: ToolBox) -> list:
        return box.specs

    def _first_message(self, ctx: AgentRunContext, box: ToolBox, extra: str = "") -> str:
        text = ctx.initial_context.text
        if extra:                                      # logic-v4: definitions of called functions, inside the same block
            text = text.rstrip("\n") + "\n\n" + extra + "\n"
        return prompts.first_message(text, box.nonce)

    def _review(self, args, seen):
        return review_submission(args, seen)

    def __init__(self, *, max_turns: int = MAX_TURNS, max_context_tokens: int = MAX_CONTEXT_TOKENS,
                 profile: Optional[LogicProfile] = None, version: Optional[str] = None):
        self.max_turns, self.max_context_tokens = max_turns, max_context_tokens
        self.profile = profile or get_profile(version)

    # ------------------------------------------------------------------ result

    def _result(self, st: _State, box: ToolBox) -> dict:
        return {
            "status_of_findings": "SUSPECTED",
            "summary": st.summary,
            "findings": [f.to_dict() for f in (st.findings or [])],
            "rejected_findings": [r.to_dict() for r in (st.rejected or [])],
            "investigation": {"turns": st.turn, "submissions": st.submissions, **box.stats()},
            "seen": box.seen.spans(),                           # source shown to the model, for coverage (L3)
            "unavailable_sources": dict(sorted(box.unavailable.items())),
            "injection_signals": box.injection_signals,
            "stopped_early": st.final_mode,
            "refusal_category": st.refusal,
            "agent_version": self.prompt_version,
            "timing": self._timing(box),
        }

    def _timing(self, box) -> Optional[dict]:
        clock = getattr(self, "_clock", None)
        if clock is None:
            return None
        out = clock.as_dict(box)
        metering = getattr(getattr(self, "_llm", None), "timing", None)
        if isinstance(metering, dict):
            out["metering"] = dict(metering)
        return out

    def _outcome(self, status: RunStatus, st: _State, box: ToolBox, reason=None, error=None) -> AgentOutcome:
        n = len(st.findings or [])
        summary = (f"{n} suspected {self.finding_noun}{'s' if n != 1 else ''}" if st.summary is not None else "No review was submitted")
        return AgentOutcome(status, reason=reason, summary=summary, result=self._result(st, box), error=error)

    # ------------------------------------------------------------------ loop

    def run(self, ctx: AgentRunContext) -> AgentOutcome:
        p = self.profile
        box = ToolBox(pinned=ctx.pinned, count_tool_calls=ctx.llm.count_tool_calls, partial_elision=p.partial_elision,
                      fold_comments=p.fold_comments)
        box.seed_from_context(ctx.initial_context)
        st = _State(findings=[], rejected=[])
        self._clock = _Clock()
        self._llm = ctx.llm
        session = ctx.llm.start_session(system=self.system_prompt, tools=self._tool_specs(box))
        extra = ""
        if p.callee_sources:
            with self._clock.phase("callee_sources"):
                extra = box.callee_section(ctx.initial_context)
        message = self._first_message(ctx, box, extra) if extra else self._first_message(ctx, box)
        note: Optional[str] = None
        recorded = 0

        def flush_trace():
            nonlocal recorded
            rows = [t.as_row() for t in box.trace[recorded:]]
            recorded = len(box.trace)
            if rows:
                try:
                    ctx.llm.record_tool_trace(rows)
                except Exception:                      # noqa: BLE001 - the trace is diagnostics; losing it must not end the review
                    logger.exception("could not record %d tool-call rows", len(rows))

        try:
            while st.turn < self.max_turns:
                if st.final_mode is None:
                    low = _low(ctx.usage)
                    if low:
                        st.final_mode, note = f"BUDGET_LOW:{low}", prompts.NUDGE_BUDGET
                st.turn += 1
                with self._clock.phase("llm_send"):
                    turn = session.send(message, note=note)
                self._clock.llm(turn)
                note = None

                if turn.stop == StopReason.REFUSAL:
                    st.refusal = turn.refusal_category
                    return self._outcome(RunStatus.INCOMPLETE, st, box, reason="MODEL_REFUSAL",
                                         error=f"The model declined to continue (category: {turn.refusal_category or 'unknown'}).")

                submits = [c for c in turn.tool_calls if c.name == "submit_review"]
                others = [c for c in turn.tool_calls if c.name != "submit_review"]
                results: dict[str, ToolResult] = {}

                if submits:
                    accepted = self._submit(submits, st, box, results)
                    if accepted:
                        for c in others:
                            results[c.id] = ToolResult(c.id, "NOT RUN: the review was already submitted.", is_error=True)
                        flush_trace()
                        return self._outcome(RunStatus.COMPLETED, st, box)

                if others:
                    size = session.estimate_next_input_tokens("")
                    if st.final_mode is None and size > self.max_context_tokens:
                        st.final_mode = "CONTEXT_LIMIT"
                        note = prompts.NUDGE_CONTEXT
                    if st.final_mode is not None:
                        st.refused_turns += 1
                        for r in box.refuse(others, st.turn, st.final_mode):
                            results[r.call_id] = r
                        flush_trace()
                        if st.refused_turns > MAX_REFUSED_TURNS:
                            return self._outcome(RunStatus.INCOMPLETE, st, box, reason="NO_RESULT",
                                                 error=f"Stopped ({st.final_mode}); the model kept requesting tools instead "
                                                       "of submitting a review.")
                        note = note or (prompts.NUDGE_CONTEXT if st.final_mode == "CONTEXT_LIMIT" else prompts.NUDGE_BUDGET)
                    else:
                        try:
                            with self._clock.phase("tools"):
                                for r in box.run_turn(others, st.turn):
                                    results[r.call_id] = r
                        finally:
                            with self._clock.phase("trace_flush"):
                                flush_trace()
                    message = [results[c.id] for c in turn.tool_calls]
                    continue

                if submits:                                    # only a rejected submission this turn
                    message = [results[c.id] for c in turn.tool_calls]
                    continue

                if turn.stop == StopReason.MAX_TOKENS:
                    message = prompts.NUDGE_TRUNCATED
                    continue
                if turn.stop == StopReason.PAUSE:
                    message = "Continue."
                    continue
                if not st.nudged_submit:                       # ended its turn in plain text
                    st.nudged_submit = True
                    message = prompts.NUDGE_SUBMIT
                    continue
                flush_trace()
                return self._outcome(RunStatus.INCOMPLETE, st, box, reason="NO_RESULT",
                                     error="The model ended without submitting a review." + (f" Its last text: {turn.text[:500]}"
                                                                                             if turn.text else ""))
            flush_trace()
            return self._outcome(RunStatus.INCOMPLETE, st, box, reason="MAX_TURNS",
                                 error=f"No review was submitted within {self.max_turns} turns.")
        except AgentError as e:                                # BudgetExhausted, StaleSnapshot, ...: keep what we have
            flush_trace()
            e.partial = self._result(st, box)
            raise
        except (LLMError, RetrievalError) as e:                # provider failure, or the PR could not be opened at all
            flush_trace()
            return self._outcome(RunStatus.FAILED, st, box, reason=e.code, error=str(e)[:500])

    def _submit(self, submits, st: _State, box: ToolBox, results: dict) -> bool:
        """Check the (first) submit_review call. True when it was accepted (the review is over)."""
        first, extra = submits[0], submits[1:]
        for c in extra:
            results[c.id] = ToolResult(c.id, "IGNORED: only one submit_review per turn is read.", is_error=True)
        st.submissions += 1
        summary, accepted, rejected, problems = self._review(first.arguments, box.seen)
        if problems:
            results[first.id] = ToolResult(first.id, "SUBMISSION REFUSED: " + "; ".join(problems) + ". Fix it and call "
                                                     "submit_review again.", is_error=True)
            return st.submissions >= MAX_SUBMISSIONS and self._give_up(st, summary)
        if rejected and st.submissions < MAX_SUBMISSIONS:
            st.findings, st.rejected = accepted, rejected
            lines = [f"- {r.title!r}: " + "; ".join(r.reasons[:4]) for r in rejected]
            results[first.id] = ToolResult(first.id, (
                f"{len(accepted)} finding(s) accepted, {len(rejected)} rejected for these problems:\n"
                + "\n".join(lines) + "\nResubmit the complete review (all findings you stand by) with exactly these problems fixed: "
                "every required field present, quotes copied exactly from source you were shown. Leave a finding out if you "
                "cannot support it. Read the source first if needed."),
                is_error=True)
            return False
        st.summary, st.findings, st.rejected = summary, accepted, rejected
        results[first.id] = ToolResult(first.id, f"Review recorded: {len(accepted)} finding(s).")
        return True

    @staticmethod
    def _give_up(st: _State, summary) -> bool:
        st.summary = summary or "The review submission could not be accepted."
        return True
