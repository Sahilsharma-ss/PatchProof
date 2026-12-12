"""
Atomic budget reservation for the scopes that concurrent reviews share: repository and user.

    reserve   one transaction: take the repository's (then the user's) advisory transaction lock, sum what the window has
              recorded PLUS every open reservation, refuse if adding this call's worst case would pass a limit, otherwise
              insert a reservation row; commit (the locks are released with the commit).
    settle    one transaction: insert the call's actual usage AND delete its reservation (store.record_llm_call). The worst
              case held by the reservation is replaced by the real figure; nothing is counted twice or lost in between.
    release   same as settle for a failed call (a row with no usage).

Because every reservation is taken under the same lock and counted by every later check, two reviews of one repository can
never together exceed its limits: the overshoot of the old check-then-call design is gone. What remains is the error of the
input-token ESTIMATE inside one reservation (the output side is exact: max_tokens). Tool calls are not estimated: they are
checked and counted in one locked transaction.

Locks are always taken repository first, then user, so two reservations never wait on each other in opposite orders. A
reservation orphaned by a crashed worker is not released automatically; it keeps counting (the call may have been billed)
until its window ends. This is deliberately conservative.

Run and review limits are in memory (usage.guard): one review runs its agents sequentially in one process, so there is no
concurrency to protect there.
"""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, select, text, update

from app.agents.core.errors import BudgetExhausted

from .guard import Consumption
from .limits import LimitSet, Limits, Scope, window_start
from .store import ReviewStore, query_consumption


def _lock(db, kind: str, ident) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"patchproof:budget:{kind}:{ident}"})


def _open_reservations(db, *, since, repo_id=None, user_id=None) -> Consumption:
    from database.models import AgentBudgetReservation as R
    scope = R.repo_id == repo_id if repo_id is not None else R.triggered_by_user_id == user_id
    row = db.execute(select(func.coalesce(func.sum(R.tokens), 0), func.coalesce(func.sum(R.cost_usd), 0),
                            func.coalesce(func.sum(R.llm_calls), 0)).where(scope, R.created_at >= since)).one()
    return Consumption(input_tokens=int(row[0]), cost_usd=Decimal(row[1]), llm_calls=int(row[2]))


def scope_consumption(db, *, since, repo_id=None, user_id=None) -> Consumption:
    """Recorded usage plus open reservations: what a check must count."""
    return query_consumption(db, since=since, repo_id=repo_id, user_id=user_id).add(
        _open_reservations(db, since=since, repo_id=repo_id, user_id=user_id))


def _over(scope: Scope, ls: LimitSet, c: Consumption, *, tokens=0, cost=Decimal(0), llm_calls=0, tool_calls=0) -> None:
    for dim, used, need, limit in (("tokens", c.tokens, tokens, ls.tokens), ("cost_usd", c.cost_usd, cost, ls.cost_usd),
                                   ("llm_calls", c.llm_calls, llm_calls, ls.llm_calls),
                                   ("tool_calls", c.tool_calls, tool_calls, ls.tool_calls)):
        if limit is not None and used + need > limit:
            raise BudgetExhausted(scope.value, dim, limit=limit, consumed=used, requested=need)


class DbBudget:
    """Repository and user limits of one review, enforced with reservations in the database."""

    def __init__(self, store: ReviewStore, limits: Limits, *, repo_id, user_id=None, review_id=None, run_id=None):
        self.store, self.limits = store, limits
        self.repo_id, self.user_id, self.review_id, self.run_id = repo_id, user_id, review_id, run_id

    def for_run(self, run_id) -> "DbBudget":
        return DbBudget(self.store, self.limits, repo_id=self.repo_id, user_id=self.user_id, review_id=self.review_id,
                        run_id=run_id)

    def _scopes(self):
        yield Scope.REPOSITORY, {"repo_id": self.repo_id}
        if self.user_id is not None:
            yield Scope.USER, {"user_id": self.user_id}

    def _locked(self, db):
        _lock(db, "repo", self.repo_id)
        if self.user_id is not None:
            _lock(db, "user", self.user_id)

    def consumed(self, scope: Scope) -> Optional[Consumption]:
        if scope == Scope.USER and self.user_id is None:
            return None
        since = window_start(self.limits.window)
        with self.store.session() as db:
            try:
                key = {"repo_id": self.repo_id} if scope == Scope.REPOSITORY else {"user_id": self.user_id}
                return scope_consumption(db, since=since, **key)
            finally:
                db.rollback()

    def check_available(self) -> None:
        """Refuse a review at once when its repository or user window is already used up."""
        since = window_start(self.limits.window)
        with self.store.session() as db:
            try:
                for scope, key in self._scopes():
                    c = scope_consumption(db, since=since, **key)
                    ls = self.limits.for_scope(scope)
                    for dim, used, limit in (("tokens", c.tokens, ls.tokens), ("cost_usd", c.cost_usd, ls.cost_usd),
                                             ("llm_calls", c.llm_calls, ls.llm_calls), ("tool_calls", c.tool_calls, ls.tool_calls)):
                        if limit is not None and used >= limit:
                            raise BudgetExhausted(scope.value, dim, limit=limit, consumed=used, requested=0)
            finally:
                db.rollback()

    def reserve_llm(self, *, tokens: int, cost: Decimal) -> uuid.UUID:
        """Reserve one call's worst case, or raise BudgetExhausted. Returns the reservation id to settle or release."""
        from database.models import AgentBudgetReservation
        since = window_start(self.limits.window)

        def go(db):
            self._locked(db)
            for scope, key in self._scopes():
                _over(scope, self.limits.for_scope(scope), scope_consumption(db, since=since, **key), tokens=tokens, cost=cost,
                      llm_calls=1)
            r = AgentBudgetReservation(run_id=self.run_id, review_id=self.review_id, repo_id=self.repo_id,
                                       triggered_by_user_id=self.user_id, tokens=tokens, cost_usd=cost, llm_calls=1)
            db.add(r)
            db.flush()
            return r.reservation_id
        return self.store.write(go)

    def reserve_tool_calls(self, n: int) -> None:
        """Check and count n tool calls in one locked transaction (the count is final: tools are not estimated)."""
        from database.models import AgentReview, AgentRun
        since = window_start(self.limits.window)

        def go(db):
            self._locked(db)
            for scope, key in self._scopes():
                _over(scope, self.limits.for_scope(scope), scope_consumption(db, since=since, **key), tool_calls=n)
            db.execute(update(AgentRun).where(AgentRun.run_id == self.run_id).values(tool_calls=AgentRun.tool_calls + n))
            db.execute(update(AgentReview).where(AgentReview.review_id == self.review_id)
                       .values(tool_calls=AgentReview.tool_calls + n))
        self.store.write(go)
