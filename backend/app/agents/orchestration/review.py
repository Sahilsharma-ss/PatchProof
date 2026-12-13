"""
The review lifecycle: one pull request, pinned once, one shared initial context, then the given agents in order.

    PENDING  -> pin the layer (head sha + base generation)            StaleSnapshot      -> INCOMPLETE (STALE_SNAPSHOT)
             -> repository / user window already used up?             BudgetExhausted    -> BUDGET_EXHAUSTED
    RUNNING  -> build the initial context once (L1)                   retrieval/DB error -> FAILED
             -> for each agent: its own run, its own run limits, the shared review limits
    finish   -> COMPLETED | INCOMPLETE | BUDGET_EXHAUSTED | FAILED (rules in `_review_status`)

How a run ends is decided here, never by the agent swallowing errors:
  * BudgetExhausted at run scope ends that agent only; at review / repository / user scope it also stops the agents after it.
  * StaleSnapshot (the pull request moved under the review) stops the review: later reads would describe another version.
  * LLM errors and any other exception fail that run; the next agent still runs.
An agent's partial result is kept: it returns it in its AgentOutcome, or attaches it to the error it raises (`error.partial`).

The orchestrator never hides usage: every LLM call goes through MeteredProvider (checked before, recorded after), and with a
store every call, run and review is committed as it happens, so a crash later loses nothing already spent.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

from sqlalchemy.exc import SQLAlchemyError

from app.agents.context.budget import ContextBudget
from app.agents.context.builder import InitialContext, build_initial_context
from app.agents.context.pinned import PinnedPr
from app.agents.core.contracts import Agent, AgentOutcome, AgentRunContext, RunStatus
from app.agents.core.errors import AgentError, BudgetExhausted, ConfigurationError, RunCancelled, StaleSnapshot
from app.agents.findings import apply_to_result, has_findings, process_findings, record_findings, summary_text
from app.agents.llm.base import LLMError, LLMProvider
from app.agents.llm.pricing import PriceBook
from app.agents.usage.guard import Consumption, UsageGuard
from app.agents.usage.ledger import DbBudget
from app.agents.usage.limits import Limits, Scope, load_limits
from app.agents.usage.metered import MemoryRecorder, MeteredProvider
from app.agents.usage.store import DbRecorder, ReviewStore
from app.retrieval import RetrievalError
from app.retrieval.access import RepoAccess

logger = logging.getLogger(__name__)

TRIGGERS = ("MANUAL", "WEBHOOK", "CLI", "TEST")
_ERROR_TEXT = 2000


@dataclass
class ReviewResult:
    review_id: uuid.UUID
    status: RunStatus
    reason: Optional[str] = None
    error: Optional[str] = None
    context: Optional[InitialContext] = None
    outcomes: dict[str, AgentOutcome] = field(default_factory=dict)
    skipped_agents: list[str] = field(default_factory=list)       # not started because the review was stopped
    usage: Consumption = field(default_factory=Consumption)
    persisted: bool = False


def _text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:_ERROR_TEXT]


def _code(exc: BaseException) -> str:
    """Stable reason for a retrieval or database error (SQLAlchemy's own `.code` is a docs link id, not ours)."""
    return exc.code if isinstance(exc, RetrievalError) else "DATABASE_ERROR"


def _review_status(outcomes: list[AgentOutcome], stop: Optional[AgentOutcome]) -> tuple[RunStatus, Optional[str]]:
    """
    stop (review-level budget or stale snapshot) decides first; then: no agents or all COMPLETED -> COMPLETED; all FAILED ->
    FAILED; any BUDGET_EXHAUSTED -> BUDGET_EXHAUSTED; otherwise (a mix) -> INCOMPLETE with the first non-completed reason.
    """
    if stop is not None:
        return stop.status, stop.reason
    if all(o.status == RunStatus.COMPLETED for o in outcomes):
        return RunStatus.COMPLETED, None
    if all(o.status == RunStatus.FAILED for o in outcomes):
        return RunStatus.FAILED, outcomes[0].reason
    for o in outcomes:
        if o.status == RunStatus.BUDGET_EXHAUSTED:
            return RunStatus.BUDGET_EXHAUSTED, o.reason
    first = next(o for o in outcomes if o.status != RunStatus.COMPLETED)
    return RunStatus.INCOMPLETE, first.reason


class ReviewOrchestrator:
    def __init__(self, *, provider: Optional[LLMProvider] = None, limits: Optional[Limits] = None,
                 store: Optional[ReviewStore] = None, prices: Optional[PriceBook] = None,
                 budget: Optional[ContextBudget] = None, session_factory=None,
                 clock: Callable[[], float] = time.monotonic, cancel: Optional[Callable[[], Optional[str]]] = None):
        self.provider = provider
        self.limits = limits or load_limits()
        self.store = store                                  # None: nothing persisted (tests, --no-persist)
        self.prices = prices or PriceBook()
        self.budget = budget or ContextBudget.from_env()
        self._sf = session_factory
        self._clock = clock
        self._cancel = cancel                               # queue jobs: -> reason (LEASE_LOST) once the review must stop

    # ------------------------------------------------------------------ helpers

    def _budget(self, access: RepoAccess, user_id, review_id) -> Optional[DbBudget]:
        """Repository / user limits: atomic reservations in the database. Without a store they are not enforced."""
        if self.store is None:
            return None
        return DbBudget(self.store, self.limits, repo_id=access.repo_id, user_id=user_id, review_id=review_id)

    def _safe(self, what: str, fn, *args, **kwargs):
        """A failed bookkeeping write is logged, never allowed to replace the review's real outcome."""
        if self.store is None:
            return None
        try:
            return fn(*args, **kwargs)
        except Exception:                                   # noqa: BLE001
            logger.exception("agent review store: %s failed", what)
            return None

    # ------------------------------------------------------------------ the review

    def run(self, access: RepoAccess, pr_number: int, agents: Sequence[Agent] = (), *, trigger: str = "MANUAL",
            user_id=None) -> ReviewResult:
        if trigger not in TRIGGERS:
            raise ValueError(f"trigger must be one of {', '.join(TRIGGERS)}")
        names = [a.name for a in agents]
        if len(set(names)) != len(names):
            raise ValueError("each agent may run once per review")
        if agents and self.provider is None:
            raise ConfigurationError("Agents need an LLM provider; none was configured.")

        review_id = uuid.uuid4()
        persisted = False
        if self.store is not None:
            review_id = self.store.create_review(repo_id=access.repo_id, pr_number=pr_number, trigger=trigger, user_id=user_id,
                                                 agents=names, limits=self.limits.as_dict())     # must succeed: it is the record
            persisted = True
        result = ReviewResult(review_id=review_id, status=RunStatus.PENDING, persisted=persisted)
        guard = UsageGuard(self.limits, clock=self._clock)
        budget = self._budget(access, user_id, review_id)
        result.usage = guard.review

        def finish(status: RunStatus, reason=None, error=None) -> ReviewResult:
            result.status, result.reason, result.error = status, reason, error
            self._safe("finish_review", self.store.finish_review if self.store else None, review_id, status,
                       reason=reason, error=error)
            return result

        try:
            if budget is not None:
                budget.check_available()
            pinned = PinnedPr.pin(access, pr_number, session_factory=self._sf,
                                  statement_timeout_ms=self.budget.statement_timeout_ms)
        except BudgetExhausted as e:
            return finish(RunStatus.BUDGET_EXHAUSTED, e.reason, e.message)
        except StaleSnapshot as e:
            return finish(RunStatus.INCOMPLETE, e.code, e.message)
        except (RetrievalError, SQLAlchemyError) as e:
            logger.warning("review %s: pin failed: %s", review_id, _text(e))
            return finish(RunStatus.FAILED, _code(e), _text(e))

        p = pinned.pins
        self._safe("start_review", self.store.start_review if self.store else None, review_id, head_sha=p.head_sha,
                   base_commit_sha=p.base_commit_sha, base_generation=p.base_generation)
        result.status = RunStatus.RUNNING

        try:
            context = build_initial_context(pinned, self.budget)
        except StaleSnapshot as e:
            return finish(RunStatus.INCOMPLETE, e.code, e.message)
        except (RetrievalError, SQLAlchemyError) as e:
            logger.warning("review %s: context failed: %s", review_id, _text(e))
            return finish(RunStatus.FAILED, _code(e), _text(e))
        result.context = context
        self._safe("set_context_stats", self.store.set_context_stats if self.store else None, review_id, context.stats())

        outcomes: list[AgentOutcome] = []
        stop: Optional[AgentOutcome] = None
        for seq, agent in enumerate(agents, start=1):
            if stop is None and self._cancel is not None and (why := self._cancel()):
                stop = AgentOutcome(RunStatus.INCOMPLETE, why[:40], error=f"The review was cancelled ({why}) before {agent.name}.")
            if stop is not None:
                result.skipped_agents.append(agent.name)
                continue
            outcome, stops_review = self._run_agent(agent, seq, review_id, access, pr_number, user_id, pinned, context,
                                                    guard, budget, result)
            outcomes.append(outcome)
            result.outcomes[agent.name] = outcome
            if stops_review:
                stop = outcome
        status, reason = _review_status(outcomes, stop)
        error = None if status == RunStatus.COMPLETED else (stop or next(
            (o for o in outcomes if o.status != RunStatus.COMPLETED), AgentOutcome(status))).error
        return finish(status, reason, error)

    def _run_agent(self, agent: Agent, seq: int, review_id, access: RepoAccess, pr_number: int, user_id,
                   pinned: PinnedPr, context: InitialContext, guard: UsageGuard, budget: Optional[DbBudget],
                   result: ReviewResult) -> tuple[AgentOutcome, bool]:
        run_guard = guard.for_run()
        started = self._clock()
        run_id = uuid.uuid4()
        recorder = MemoryRecorder()
        run_budget = None
        if self.store is not None:
            created = self._safe("create_run", self.store.create_run, review_id=review_id, repo_id=access.repo_id,
                                 agent=agent.name, seq=seq, provider=self.provider.name, model=self.provider.model,
                                 prompt_version=agent.prompt_version, limits=self.limits.run.as_dict())
            if created is not None:
                run_id = created
                recorder = DbRecorder(self.store, run_id=run_id, review_id=review_id, repo_id=access.repo_id, user_id=user_id,
                                      agent=agent.name, pr_number=pr_number)
                run_budget = budget.for_run(run_id)

        stops_review = False
        try:
            if self.store is not None and run_budget is None:
                raise AgentError("The run could not be recorded, so its usage could not be enforced; not started.")
            llm = MeteredProvider(self.provider, run_guard, recorder, self.prices, budget=run_budget, cancel=self._cancel)
            ctx = AgentRunContext(review_id=review_id, run_id=run_id, pinned=pinned, initial_context=context, llm=llm,
                                  usage=run_guard, prior=dict(result.outcomes))
            outcome = agent.run(ctx)
            if not isinstance(outcome, AgentOutcome) or outcome.status not in (
                    RunStatus.COMPLETED, RunStatus.INCOMPLETE, RunStatus.BUDGET_EXHAUSTED, RunStatus.FAILED):
                outcome = AgentOutcome(RunStatus.FAILED, "INVALID_OUTCOME", error=f"{agent.name} returned {outcome!r:.200}")
        except BudgetExhausted as e:
            outcome = AgentOutcome(RunStatus.BUDGET_EXHAUSTED, e.reason, result=e.partial, error=e.message)
            stops_review = e.scope != Scope.RUN.value
        except StaleSnapshot as e:
            outcome = AgentOutcome(RunStatus.INCOMPLETE, e.code, result=e.partial, error=e.message)
            stops_review = True
        except RunCancelled as e:                           # the job lost its lease: nothing more may be spent or published
            outcome = AgentOutcome(RunStatus.INCOMPLETE, e.code, result=e.partial, error=e.message)
            stops_review = True
        except AgentError as e:
            outcome = AgentOutcome(RunStatus.FAILED, e.code, result=e.partial, error=e.message)
        except LLMError as e:
            outcome = AgentOutcome(RunStatus.FAILED, e.code, error=_text(e))
        except Exception as e:                              # noqa: BLE001 - a broken agent must not take the review down
            logger.exception("review %s: agent %s crashed", review_id, agent.name)
            outcome = AgentOutcome(RunStatus.FAILED, "INTERNAL_ERROR", error=_text(e))

        self._findings(agent.name, outcome, pinned, context, run_id=run_id, review_id=review_id, access=access,
                       pr_number=pr_number, persisted=run_budget is not None)
        wall_ms = int((self._clock() - started) * 1000)
        self._safe("finish_run", self.store.finish_run if self.store else None, run_id, outcome.status,
                   reason=outcome.reason, summary=outcome.summary, result=outcome.result, error=outcome.error, wall_ms=wall_ms)
        return outcome, stops_review

    def _findings(self, agent: str, outcome: AgentOutcome, pinned: PinnedPr, context: InitialContext, *, run_id, review_id,
                  access: RepoAccess, pr_number: int, persisted: bool) -> None:
        """
        L3: validate the run's findings (complete or partial) at the pins, deduplicate, add coverage, store them. Runs after the
        agent and outside its budgets (no LLM call). A failure here is logged and recorded in the result; it never changes how
        the run ended.
        """
        if not has_findings(outcome.result):
            return
        try:
            report = process_findings(pinned, context, agent, outcome.result)
        except Exception as e:                              # noqa: BLE001
            logger.exception("review %s: findings validation of %s failed", review_id, agent)
            outcome.result["validation"] = {"status": "FAILED", "reason": "INTERNAL_ERROR", "error": _text(e)}
            return
        apply_to_result(outcome.result, report)
        if outcome.summary is not None and outcome.result.get("summary") is not None:
            outcome.summary = summary_text(report)
        if persisted:
            self._safe("record_findings", record_findings, self.store, run_id=run_id, review_id=review_id,
                       repo_id=access.repo_id, pr_number=pr_number, head_sha=pinned.pins.head_sha, agent=agent,
                       records=report.records)
