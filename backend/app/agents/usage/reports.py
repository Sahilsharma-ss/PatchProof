"""
Read-only usage reports for the API and the dashboard, computed from the recorded reviews, runs and LLM calls (migration 0015).

Nothing here is estimated or invented: every number is a SUM/COUNT over stored rows, and the limits are the configured ones
(usage.limits). When the tables do not exist (0015 not applied to that database), every report says `available: false`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.core.contracts import RunStatus

from .guard import remaining
from .limits import Limits, Scope, window_start
from .store import query_consumption, tables_available

STATUSES = [s.value for s in RunStatus]
MAX_PAGE = 100


def _tokens(m):
    return m.input_tokens + m.cache_read_tokens + m.cache_write_tokens + m.output_tokens


def _usage_row(tokens, cost, llm_calls, tool_calls, unknown=0) -> dict:
    return {"tokens": int(tokens or 0), "cost_usd": str(cost or 0), "llm_calls": int(llm_calls or 0),
            "tool_calls": int(tool_calls or 0), "cost_unknown_calls": int(unknown or 0)}


def unavailable(scope: str) -> dict:
    return {"available": False, "scope": scope,
            "detail": "Agent usage tracking is not set up on this database yet (migration 0015 is not applied)."}


def _window(limits: Limits, now: Optional[datetime]) -> dict:
    start = window_start(limits.window, now)
    return {"window": limits.window, "since": start.isoformat()}


def _status_counts(db: Session, where) -> dict:
    from database.models import AgentReview
    rows = db.execute(select(AgentReview.status, func.count()).where(*where).group_by(AgentReview.status)).all()
    out = {s: 0 for s in STATUSES}
    out.update({s: int(n) for s, n in rows})
    return out


def _by_agent(db: Session, where) -> list[dict]:
    from database.models import AgentRun
    r = AgentRun
    rows = db.execute(select(
        r.agent, func.count(), func.sum(_tokens(r)), func.sum(r.cost_usd), func.sum(r.llm_calls), func.sum(r.tool_calls),
        func.sum(r.cost_unknown_calls), func.avg(r.wall_ms),
        *[func.count().filter(r.status == s) for s in STATUSES],
    ).where(*where).group_by(r.agent).order_by(r.agent)).all()
    out = []
    for row in rows:
        out.append({"agent": row[0], "runs": int(row[1]), **_usage_row(row[2], row[3], row[4], row[5], row[6]),
                    "avg_wall_ms": None if row[7] is None else int(row[7]),
                    "statuses": {s: int(n) for s, n in zip(STATUSES, row[8:])}})
    return out


def _by_pr(db: Session, where, limit: int) -> list[dict]:
    from database.models import AgentReview
    v = AgentReview
    rows = db.execute(select(
        v.pr_number, func.count(), func.sum(_tokens(v)), func.sum(v.cost_usd), func.sum(v.llm_calls), func.sum(v.tool_calls),
        func.sum(v.cost_unknown_calls), func.max(v.created_at),
    ).where(*where).group_by(v.pr_number).order_by(func.max(v.created_at).desc()).limit(limit)).all()
    out = []
    for row in rows:
        latest = db.execute(select(v.status, v.status_reason).where(*where, v.pr_number == row[0])
                            .order_by(v.created_at.desc()).limit(1)).first()
        out.append({"pr_number": int(row[0]), "reviews": int(row[1]), **_usage_row(row[2], row[3], row[4], row[5], row[6]),
                    "last_review_at": row[7].isoformat() if row[7] else None,
                    "last_status": latest[0] if latest else None, "last_status_reason": latest[1] if latest else None})
    return out


def repository_usage(db: Session, repo_id, limits: Limits, *, now: Optional[datetime] = None, pr_limit: int = 20) -> dict:
    """Usage of one repository in the current window: consumed, limit, remaining, by agent, by pull request, review statuses."""
    if not tables_available(db):
        return unavailable("repository")
    from database.models import AgentReview, AgentRun
    w = _window(limits, now)
    since = window_start(limits.window, now)
    consumed = query_consumption(db, since=since, repo_id=repo_id)
    ls = limits.for_scope(Scope.REPOSITORY)
    return {
        "available": True, "scope": "repository", **w,
        "consumed": consumed.as_dict(), "limits": ls.as_dict(), "remaining": remaining(ls, consumed),
        "per_review_limits": limits.review.as_dict(), "per_run_limits": limits.run.as_dict(),
        "review_statuses": _status_counts(db, [AgentReview.repo_id == repo_id, AgentReview.created_at >= since]),
        "by_agent": _by_agent(db, [AgentRun.repo_id == repo_id, AgentRun.created_at >= since]),
        "by_pr": _by_pr(db, [AgentReview.repo_id == repo_id, AgentReview.created_at >= since], min(max(pr_limit, 1), MAX_PAGE)),
    }


def user_usage(db: Session, user_id, limits: Limits, *, now: Optional[datetime] = None) -> dict:
    """Usage of the reviews one user triggered, in the current window, across all repositories."""
    if not tables_available(db):
        return unavailable("user")
    from database.models import AgentReview, AgentRun
    w = _window(limits, now)
    since = window_start(limits.window, now)
    consumed = query_consumption(db, since=since, user_id=user_id)
    ls = limits.for_scope(Scope.USER)
    mine = select(AgentReview.review_id).where(AgentReview.triggered_by_user_id == user_id)
    return {
        "available": True, "scope": "user", **w,
        "consumed": consumed.as_dict(), "limits": ls.as_dict(), "remaining": remaining(ls, consumed),
        "review_statuses": _status_counts(db, [AgentReview.triggered_by_user_id == user_id, AgentReview.created_at >= since]),
        "by_agent": _by_agent(db, [AgentRun.review_id.in_(mine), AgentRun.created_at >= since]),
    }


def _review_dict(v, runs) -> dict:
    return {
        "review_id": str(v.review_id), "pr_number": v.pr_number, "status": v.status, "status_reason": v.status_reason,
        "trigger": v.trigger, "head_sha": v.head_sha, "base_commit_sha": v.base_commit_sha, "base_generation": v.base_generation,
        "agents": v.agents, "error": v.error, "context_stats": v.context_stats,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "started_at": v.started_at.isoformat() if v.started_at else None,
        "finished_at": v.finished_at.isoformat() if v.finished_at else None,
        **_usage_row(_tokens(v), v.cost_usd, v.llm_calls, v.tool_calls, v.cost_unknown_calls),
        "runs": [{
            "run_id": str(r.run_id), "agent": r.agent, "seq": r.seq, "status": r.status, "status_reason": r.status_reason,
            "provider": r.provider, "model": r.model, "prompt_version": r.prompt_version, "wall_ms": r.wall_ms,
            "summary": r.summary, "error": r.error,
            **_usage_row(_tokens(r), r.cost_usd, r.llm_calls, r.tool_calls, r.cost_unknown_calls),
        } for r in runs],
    }


def list_reviews(db: Session, repo_id, *, pr_number: Optional[int] = None, status: Optional[str] = None,
                 limit: int = 20, offset: int = 0) -> dict:
    """Reviews of one repository, newest first, each with its agent runs."""
    if not tables_available(db):
        return unavailable("reviews")
    from database.models import AgentReview, AgentRun
    limit, offset = min(max(int(limit), 1), MAX_PAGE), max(int(offset), 0)
    where = [AgentReview.repo_id == repo_id]
    if pr_number is not None:
        where.append(AgentReview.pr_number == pr_number)
    if status is not None:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        where.append(AgentReview.status == status)
    total = db.execute(select(func.count()).select_from(AgentReview).where(*where)).scalar()
    reviews = db.execute(select(AgentReview).where(*where).order_by(AgentReview.created_at.desc())
                         .limit(limit).offset(offset)).scalars().all()
    runs: dict = {}
    if reviews:
        for r in db.execute(select(AgentRun).where(AgentRun.review_id.in_([v.review_id for v in reviews]))
                            .order_by(AgentRun.seq)).scalars():
            runs.setdefault(r.review_id, []).append(r)
    return {"available": True, "total": int(total), "limit": limit, "offset": offset,
            "items": [_review_dict(v, runs.get(v.review_id, [])) for v in reviews]}
