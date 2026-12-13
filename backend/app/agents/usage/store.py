"""
Durable records of reviews, agent runs and LLM calls (migration 0015).

Every write is its own short transaction on its own session and is committed at once: usage is never lost when a run later
fails, and no write ever shares a transaction with the retrieval layer's READ ONLY transactions.

`tables_available()` lets callers run against a database where 0015 is not applied yet (the live database until it is
approved): the API then reports usage tracking as unavailable instead of failing.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Optional

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app.agents.core.contracts import RunStatus

from .guard import Consumption
from .metered import LLMCallRecord

SessionFactory = Callable[[], Session]


def default_session_factory() -> SessionFactory:
    from database.connection import SessionLocal                 # imported late: it connects using DATABASE_URL
    return SessionLocal


def tables_available(db: Session) -> bool:
    return bool(db.execute(text("SELECT to_regclass('public.agent_llm_calls') IS NOT NULL")).scalar())


def tool_trace_available(db: Session) -> bool:
    """Migration 0016 (agent_tool_calls, agent_budget_reservations)."""
    return bool(db.execute(text("SELECT to_regclass('public.agent_tool_calls') IS NOT NULL")).scalar())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clip(value: Optional[str], n: int) -> Optional[str]:
    return None if value is None else value[:n]


class ReviewStore:
    def __init__(self, session_factory: SessionFactory | None = None):
        self._sf = session_factory or default_session_factory()

    def session(self) -> Session:
        return self._sf()

    def write(self, fn):
        """Run fn(db) in its own transaction and commit."""
        with self._sf() as db:
            try:
                out = fn(db)
                db.commit()
                return out
            except Exception:
                db.rollback()
                raise

    def publish(self, fn):
        """Write an authoritative record of the review (the review row and its status, runs and their results, findings).
        Same as `write` here; `FencedReviewStore` checks the job's lease in the same transaction (docs/33). Usage records
        (LLM calls, tool calls) use `write`: money that was spent is always recorded."""
        return self.write(fn)

    # ------------------------------------------------------------------ reviews

    def create_review(self, *, repo_id, pr_number: int, trigger: str, user_id=None, agents: list[str], limits: dict) -> uuid.UUID:
        from database.models import AgentReview

        def go(db):
            r = AgentReview(repo_id=repo_id, pr_number=pr_number, trigger=trigger, triggered_by_user_id=user_id, agents=agents,
                            limits=limits, status=RunStatus.PENDING.value)
            db.add(r)
            db.flush()
            self._link_job(db, r.review_id)
            return r.review_id
        return self.publish(go)

    def _link_job(self, db: Session, review_id) -> None:
        """Hook: FencedReviewStore records the queue job that runs the review (migration 0018)."""

    def start_review(self, review_id, *, head_sha: str, base_commit_sha: Optional[str], base_generation: Optional[int]) -> None:
        from database.models import AgentReview
        self.publish(lambda db: db.execute(update(AgentReview).where(AgentReview.review_id == review_id).values(
            status=RunStatus.RUNNING.value, head_sha=head_sha, base_commit_sha=base_commit_sha, base_generation=base_generation,
            started_at=_now())))

    def set_context_stats(self, review_id, stats: dict) -> None:
        from database.models import AgentReview
        self.publish(lambda db: db.execute(update(AgentReview).where(AgentReview.review_id == review_id).values(context_stats=stats)))

    def finish_review(self, review_id, status: RunStatus, *, reason: Optional[str] = None, error: Optional[str] = None) -> None:
        from database.models import AgentReview
        self.publish(lambda db: db.execute(update(AgentReview).where(AgentReview.review_id == review_id).values(
            status=status.value, status_reason=_clip(reason, 40), error=error, finished_at=_now())))

    # ------------------------------------------------------------------ runs

    def create_run(self, *, review_id, repo_id, agent: str, seq: int, provider: str, model: str, prompt_version: str,
                   limits: dict) -> uuid.UUID:
        from database.models import AgentRun

        def go(db):
            r = AgentRun(review_id=review_id, repo_id=repo_id, agent=agent, seq=seq, provider=provider, model=model,
                         prompt_version=prompt_version, limits=limits, status=RunStatus.RUNNING.value, started_at=_now())
            db.add(r)
            db.flush()
            return r.run_id
        return self.publish(go)

    def finish_run(self, run_id, status: RunStatus, *, reason=None, summary=None, result=None, error=None, wall_ms=None) -> None:
        from database.models import AgentRun
        self.publish(lambda db: db.execute(update(AgentRun).where(AgentRun.run_id == run_id).values(
            status=status.value, status_reason=_clip(reason, 40), summary=summary, result=result, error=error, wall_ms=wall_ms,
            finished_at=_now())))

    # ------------------------------------------------------------------ usage

    def record_llm_call(self, *, run_id, review_id, repo_id, user_id, agent: str, pr_number: int, rec: LLMCallRecord,
                        reservation=None) -> None:
        """Record one call and, in the SAME transaction, delete its budget reservation (reconciliation, usage.ledger)."""
        from database.models import AgentBudgetReservation, AgentLlmCall, AgentReview, AgentRun
        t = rec.turn
        u = t.usage if t else None

        def go(db):
            if reservation is not None:
                db.execute(delete(AgentBudgetReservation).where(AgentBudgetReservation.reservation_id == reservation))
            db.add(AgentLlmCall(
                run_id=run_id, review_id=review_id, repo_id=repo_id, triggered_by_user_id=user_id, agent=agent, pr_number=pr_number,
                seq=rec.seq, provider=rec.provider, requested_model=rec.requested_model, served_model=t.model if t else None,
                input_tokens=u.input_tokens if u else 0, output_tokens=u.output_tokens if u else 0,
                cache_read_tokens=u.cache_read_tokens if u else 0, cache_write_tokens=u.cache_write_tokens if u else 0,
                estimated_input_tokens=rec.estimated_input_tokens, cost_usd=rec.cost_usd, latency_ms=t.latency_ms if t else None,
                stop_reason=t.stop.value if t else None, refusal_category=_clip(t.refusal_category, 40) if t else None,
                request_id=_clip(t.request_id, 120) if t else None, error_code=_clip(rec.error_code, 40)))
            if t is None:
                return
            for model, key, ident in ((AgentRun, AgentRun.run_id, run_id), (AgentReview, AgentReview.review_id, review_id)):
                db.execute(update(model).where(key == ident).values(
                    llm_calls=model.llm_calls + 1,
                    input_tokens=model.input_tokens + u.input_tokens, output_tokens=model.output_tokens + u.output_tokens,
                    cache_read_tokens=model.cache_read_tokens + u.cache_read_tokens,
                    cache_write_tokens=model.cache_write_tokens + u.cache_write_tokens,
                    cost_usd=model.cost_usd + (rec.cost_usd or Decimal(0)),
                    cost_unknown_calls=model.cost_unknown_calls + (0 if rec.cost_usd is not None else 1),
                    llm_latency_ms=model.llm_latency_ms + t.latency_ms))
        self.write(go)

    def record_tool_calls(self, *, run_id, review_id, n: int) -> None:
        from database.models import AgentReview, AgentRun

        def go(db):
            db.execute(update(AgentRun).where(AgentRun.run_id == run_id).values(tool_calls=AgentRun.tool_calls + n))
            db.execute(update(AgentReview).where(AgentReview.review_id == review_id).values(tool_calls=AgentReview.tool_calls + n))
        self.write(go)

    def record_tool_trace(self, *, run_id, review_id, repo_id, rows: list[dict]) -> None:
        """Tool calls of one turn (agent_tool_calls, migration 0016)."""
        from database.models import AgentToolCall
        if not rows:
            return
        self.write(lambda db: db.add_all([AgentToolCall(run_id=run_id, review_id=review_id, repo_id=repo_id, **r) for r in rows]))

    def window_consumption(self, *, since: datetime, repo_id=None, user_id=None) -> Consumption:
        """What a repository (or a user's triggered reviews) consumed since `since`, from the recorded calls and runs."""
        with self._sf() as db:
            try:
                return query_consumption(db, since=since, repo_id=repo_id, user_id=user_id)
            finally:
                db.rollback()


def query_consumption(db: Session, *, since: datetime, repo_id=None, user_id=None) -> Consumption:
    """Sum of successful LLM calls and of tool calls since `since`, for one repository or one triggering user."""
    from database.models import AgentLlmCall, AgentReview, AgentRun
    if (repo_id is None) == (user_id is None):
        raise ValueError("exactly one of repo_id / user_id")
    c = AgentLlmCall
    scope = c.repo_id == repo_id if repo_id is not None else c.triggered_by_user_id == user_id
    row = db.execute(select(
        func.coalesce(func.sum(c.input_tokens + c.cache_read_tokens + c.cache_write_tokens), 0),
        func.coalesce(func.sum(c.output_tokens), 0), func.coalesce(func.sum(c.cost_usd), 0),
        func.count(c.call_id).filter(c.error_code.is_(None), c.cost_usd.is_(None)),
        func.count(c.call_id).filter(c.error_code.is_(None)), func.coalesce(func.sum(c.latency_ms), 0),
    ).where(scope, c.created_at >= since)).one()
    rscope = AgentRun.repo_id == repo_id if repo_id is not None else AgentRun.review_id.in_(
        select(AgentReview.review_id).where(AgentReview.triggered_by_user_id == user_id))
    tools = db.execute(select(func.coalesce(func.sum(AgentRun.tool_calls), 0)).where(rscope, AgentRun.created_at >= since)).scalar()
    return Consumption(input_tokens=int(row[0]), output_tokens=int(row[1]), cost_usd=Decimal(row[2]), cost_unknown_calls=int(row[3]),
                       llm_calls=int(row[4]), tool_calls=int(tools), llm_latency_ms=int(row[5]))


class FencedReviewStore(ReviewStore):
    """
    The store of a review run by a queue job (docs/33). Every authoritative write first runs `queue.verify_lease` in the SAME
    transaction: it locks the job row and checks the worker still owns the job (owner, fence, unexpired lease). A worker whose
    lease expired, or whose job was reclaimed, therefore cannot create, finish or add findings to a review, even if it keeps
    running. The reaper takes the same row lock, so a publication and a reap never interleave. A refused write sets
    `claim.lost`, which the review's cancel check reads before the next LLM or tool call.
    """

    def __init__(self, session_factory: SessionFactory | None, claim, *, expected_head: Optional[str] = None):
        super().__init__(session_factory)
        self.claim = claim
        self.expected_head = expected_head          # the layer head the job decided to review: recorded at once, so a review
                                                    # that ends before pinning (e.g. budget) still counts for that head

    def publish(self, fn):
        from app.indexing import queue

        def go(db):
            if not queue.verify_lease(db, self.claim):
                lost = getattr(self.claim, "lost", None)
                if lost is not None:
                    lost.set()
                raise queue.LeaseLost("the review job's lease is no longer held; the review may not be published")
            return fn(db)
        return self.write(go)

    def _link_job(self, db: Session, review_id) -> None:
        db.execute(text("UPDATE agent_reviews SET job_id = :j, job_fence = :f, head_sha = COALESCE(head_sha, :h) WHERE review_id = :r"),
                   {"j": self.claim.job_id, "f": self.claim.fence, "h": self.expected_head, "r": review_id})


class DbRecorder:
    """UsageRecorder that persists every call of one agent run."""

    def __init__(self, store: ReviewStore, *, run_id, review_id, repo_id, user_id, agent: str, pr_number: int):
        self._s = store
        self._k = dict(run_id=run_id, review_id=review_id, repo_id=repo_id, user_id=user_id, agent=agent, pr_number=pr_number)

    def on_llm_call(self, record: LLMCallRecord, reservation=None) -> None:
        self._s.record_llm_call(rec=record, reservation=reservation, **self._k)

    def on_tool_trace(self, rows: list[dict]) -> None:
        self._s.record_tool_trace(run_id=self._k["run_id"], review_id=self._k["review_id"], repo_id=self._k["repo_id"], rows=rows)

    def on_tool_calls(self, n: int) -> None:
        self._s.record_tool_calls(run_id=self._k["run_id"], review_id=self._k["review_id"], n=n)
