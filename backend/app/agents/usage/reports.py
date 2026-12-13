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
from app.agents.findings.store import findings_available

from .store import query_consumption, tables_available, tool_trace_available

STATUSES = [s.value for s in RunStatus]
MAX_PAGE = 100
# Findings are results only once their review has finished and was not abandoned. A running review's findings (recorded run by
# run) and those of a review whose worker lost its lease are not shown as results (docs/33, Stage 7).
FINAL_REVIEW_STATUSES = ("COMPLETED", "INCOMPLETE", "BUDGET_EXHAUSTED", "FAILED")
ABANDONED_REASONS = ("WORKER_LOST", "LEASE_LOST", "PUBLICATION_FAILED")


def is_final(status, reason) -> bool:
    return status in FINAL_REVIEW_STATUSES and (reason or "") not in ABANDONED_REASONS


def _final_review_ids():
    """Subquery: ids of reviews whose findings are results."""
    from database.models import AgentReview as V
    return select(V.review_id).where(V.status.in_(FINAL_REVIEW_STATUSES),
                                     func.coalesce(V.status_reason, "").not_in(ABANDONED_REASONS))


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
        "needs_attention": _needs_attention(db, user_id, since),
        "findings": _finding_counts(db, user_id),
    }


ATTENTION_LIMIT = 5
_NOT_COMPLETED = (RunStatus.INCOMPLETE.value, RunStatus.BUDGET_EXHAUSTED.value, RunStatus.FAILED.value)


def _needs_attention(db: Session, user_id, since) -> list[dict]:
    """The user's latest reviews in the window that ended without completing, with why. Only repositories the user is still
    linked to (a link that is not revoked) are listed; opening one goes through the full repository authorization."""
    from database.models import AgentReview
    from database.models.repository import Repository
    from database.models.user_repository import UserRepository
    v = AgentReview
    rows = db.execute(
        select(v.review_id, v.pr_number, v.status, v.status_reason, v.error, v.finished_at, v.created_at,
               Repository.github_repo_id, Repository.full_name)
        .join(Repository, Repository.repo_id == v.repo_id)
        .join(UserRepository, (UserRepository.repo_id == v.repo_id) & (UserRepository.user_id == user_id)
              & UserRepository.revoked_at.is_(None))
        .where(v.triggered_by_user_id == user_id, v.created_at >= since, v.status.in_(_NOT_COMPLETED))
        .order_by(v.created_at.desc()).limit(ATTENTION_LIMIT)).all()
    return [{"review_id": str(r[0]), "pr_number": r[1], "status": r[2], "status_reason": r[3], "error": (r[4] or "")[:300] or None,
             "finished_at": r[5].isoformat() if r[5] else None, "created_at": r[6].isoformat() if r[6] else None,
             "repository_id": r[7], "repository": r[8]} for r in rows]


def _finding_counts(db: Session, user_id) -> Optional[dict]:
    """Stored findings by status in the repositories the user is linked to (all time). None when 0017 is not applied."""
    if not findings_available(db):
        return None
    from database.models import AgentFinding as F
    from database.models.user_repository import UserRepository
    rows = db.execute(
        select(F.status, func.count())
        .join(UserRepository, (UserRepository.repo_id == F.repo_id) & (UserRepository.user_id == user_id)
              & UserRepository.revoked_at.is_(None))
        .where(F.review_id.in_(_final_review_ids()))
        .group_by(F.status)).all()
    got = dict(rows)
    return {s: int(got.get(s, 0)) for s in FINDING_STATUSES}


def _review_dict(v, runs) -> dict:
    final = is_final(v.status, v.status_reason)
    return {
        "review_id": str(v.review_id), "pr_number": v.pr_number, "status": v.status, "status_reason": v.status_reason,
        "findings_final": final,                    # False: still running, or abandoned; its findings are not results
        "trigger": v.trigger, "head_sha": v.head_sha, "base_commit_sha": v.base_commit_sha, "base_generation": v.base_generation,
        "agents": v.agents, "error": v.error, "context_stats": v.context_stats,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "started_at": v.started_at.isoformat() if v.started_at else None,
        "finished_at": v.finished_at.isoformat() if v.finished_at else None,
        **_usage_row(_tokens(v), v.cost_usd, v.llm_calls, v.tool_calls, v.cost_unknown_calls),
        "runs": [{
            "run_id": str(r.run_id), "agent": r.agent, "seq": r.seq, "status": r.status, "status_reason": r.status_reason,
            "provider": r.provider, "model": r.model, "prompt_version": r.prompt_version, "wall_ms": r.wall_ms,
            "summary": r.summary, "error": r.error, **_result_brief(r.result if final else None),
            **_usage_row(_tokens(r), r.cost_usd, r.llm_calls, r.tool_calls, r.cost_unknown_calls),
        } for r in runs],
    }


def _result_brief(result) -> dict:
    """Counts from an agent's stored result (the Logic Agent's shape), for list views. Absent keys stay None."""
    if not isinstance(result, dict):
        return {"findings": None, "stopped_early": None}
    v = result.get("validation")
    if isinstance(v, dict) and v.get("status") in ("CHECKED", "NOT_RUN"):         # validated at the pins (L3)
        return {"findings": int(v.get("suspected") or 0), "rejected_findings": int(v.get("rejected_evidence") or 0),
                "stopped_early": result.get("stopped_early")}
    f = result.get("findings")
    return {"findings": len(f) if isinstance(f, list) else None, "stopped_early": result.get("stopped_early")}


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


TRACE_LIMIT = 500


def review_detail(db: Session, repo_id, review_id) -> Optional[dict]:
    """One review of one repository with each run's stored result and tool-call trace. None when it is not that repository's."""
    if not tables_available(db):
        return unavailable("review")
    from database.models import AgentReview, AgentRun
    v = db.execute(select(AgentReview).where(AgentReview.review_id == review_id, AgentReview.repo_id == repo_id)).scalar_one_or_none()
    if v is None:
        return None
    runs = db.execute(select(AgentRun).where(AgentRun.review_id == v.review_id).order_by(AgentRun.seq)).scalars().all()
    out = {"available": True, **_review_dict(v, runs)}
    has_trace = tool_trace_available(db)
    traces: dict = {}
    if has_trace and runs:
        from database.models import AgentToolCall
        t = AgentToolCall
        for row in db.execute(select(t).where(t.review_id == v.review_id).order_by(t.run_id, t.seq).limit(TRACE_LIMIT)).scalars():
            traces.setdefault(row.run_id, []).append({
                "turn": row.turn, "seq": row.seq, "tool": row.tool, "arguments": row.arguments, "outcome": row.outcome,
                "error_code": row.error_code, "result_chars": row.result_chars, "latency_ms": row.latency_ms})
    stored = findings_available(db)
    by_run: dict = {}
    if stored and runs:
        from database.models import AgentFinding
        for row in db.execute(select(AgentFinding).where(AgentFinding.review_id == v.review_id)
                              .order_by(AgentFinding.run_id, AgentFinding.seq)).scalars():
            by_run.setdefault(row.run_id, []).append(finding_dict(row))
    final = out["findings_final"]
    for item, r in zip(out["runs"], runs):
        item["result"] = r.result if final else _without_findings(r.result)
        item["tool_trace"] = traces.get(r.run_id, []) if has_trace else None
        if not final:                               # running or abandoned: no findings are shown as results
            item["findings"] = []
        elif stored:
            item["findings"] = by_run.get(r.run_id, [])
        else:                                       # 0017 not applied: the validated findings kept in the run's result, if any
            vf = r.result.get("validated_findings") if isinstance(r.result, dict) else None
            item["findings"] = vf if isinstance(vf, list) else None
    out["tool_trace_available"] = has_trace
    out["findings_available"] = stored
    return out


def _without_findings(result):
    if not isinstance(result, dict):
        return result
    return {k: v for k, v in result.items() if k not in ("findings", "validated_findings", "rejected_findings")}


FINDING_STATUSES = ("SUSPECTED", "REJECTED_EVIDENCE", "VERIFIED")
SEVERITIES = ("critical", "high", "medium", "low")


def finding_dict(f) -> dict:
    return {"finding_id": str(f.finding_id), "run_id": str(f.run_id), "review_id": str(f.review_id), "pr_number": f.pr_number,
            "head_sha": f.head_sha, "agent": f.agent, "seq": f.seq, "local_id": f.local_id, "status": f.status,
            "category": f.category, "severity": f.severity, "confidence": f.confidence, "pr_relation": f.pr_relation,
            "title": f.title, "explanation": f.explanation, "trigger": f.trigger_example, "symbol": f.symbol, "path": f.path,
            "start_line": f.start_line, "end_line": f.end_line, "version": f.version, "evidence": f.evidence,
            "affected_symbols": f.affected_symbols, "rejection_reasons": f.rejection_reasons, "merged_from": f.merged_from,
            "merged_titles": f.merged_titles, "created_at": f.created_at.isoformat() if f.created_at else None}


def list_findings(db: Session, repo_id, *, status: Optional[str] = "SUSPECTED", severity: Optional[str] = None,
                  pr_number: Optional[int] = None, limit: int = 50, offset: int = 0) -> dict:
    """Stored findings of one repository, newest review first. Defaults to SUSPECTED: rejected ones are records, not findings."""
    if status is not None and status not in FINDING_STATUSES:
        raise ValueError(f"status must be one of {', '.join(FINDING_STATUSES)}")
    if severity is not None and severity not in SEVERITIES:
        raise ValueError(f"severity must be one of {', '.join(SEVERITIES)}")
    if not tables_available(db) or not findings_available(db):
        return unavailable("findings")
    from database.models import AgentFinding as F
    limit, offset = min(max(int(limit), 1), MAX_PAGE), max(int(offset), 0)
    final = F.review_id.in_(_final_review_ids())
    where = [F.repo_id == repo_id, final]
    if status is not None:
        where.append(F.status == status)
    if severity is not None:
        where.append(F.severity == severity)
    if pr_number is not None:
        where.append(F.pr_number == pr_number)
    total = db.execute(select(func.count()).select_from(F).where(*where)).scalar()
    rows = db.execute(select(F).where(*where).order_by(F.created_at.desc(), F.review_id, F.seq)
                      .limit(limit).offset(offset)).scalars().all()
    counts = dict(db.execute(select(F.status, func.count()).where(F.repo_id == repo_id, final).group_by(F.status)).all())
    return {"available": True, "total": int(total), "limit": limit, "offset": offset,
            "counts": {s: int(counts.get(s, 0)) for s in FINDING_STATUSES},
            "findings": [finding_dict(r) for r in rows]}
