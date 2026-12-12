"""
Agent usage endpoints (read-only), for the dashboard. Numbers come from the recorded reviews, runs and LLM calls
(app.agents.usage.reports); limits are the configured ones. Enforcement is not here: it happens in the backend before every
LLM and tool call (app.agents.usage.guard), so these endpoints only report.

    /api/usage/me                                        the current user's triggered reviews, current window
    /api/repositories/{repository_id}/usage              one repository: consumed / limit / remaining, by agent, by PR, statuses
    /api/repositories/{repository_id}/reviews            reviews of one repository with their agent runs
    /api/repositories/{repository_id}/reviews/{id}       one review: each run's result (findings, termination) and tool trace

Repository endpoints use the same authorization as retrieval: a repository the user may not read is a 404, like an unknown one.
On a database without migration 0015 every endpoint answers 200 with `available: false`.
"""
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.agents.core.errors import ConfigurationError
from app.agents.usage import reports
from app.agents.usage.limits import Limits, load_limits
from app.authz import hook as authz_hook
from app.deps import current_user, get_db
from app.retrieval import RepoAccess, authorize_repository, begin_read_transaction
from database.models.user import User

router = APIRouter(tags=["Agent usage"])


def get_limits() -> Limits:
    try:
        return load_limits()
    except ConfigurationError as e:
        raise HTTPException(status_code=500, detail=f"Usage limits are misconfigured: {e.message}")


def get_access(repository_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> RepoAccess:
    authz_hook.refresh_link(db, user.user_id, repository_id)
    begin_read_transaction(db)
    return authorize_repository(db, user.user_id, repository_id)


@router.get("/api/usage/me", response_model=dict)
def my_usage(user: User = Depends(current_user), db: Session = Depends(get_db), limits: Limits = Depends(get_limits)):
    begin_read_transaction(db)
    return reports.user_usage(db, user.user_id, limits)


@router.get("/api/repositories/{repository_id}/usage", response_model=dict)
def repository_usage(pr_limit: int = Query(20, ge=1, le=reports.MAX_PAGE), access: RepoAccess = Depends(get_access),
                     db: Session = Depends(get_db), limits: Limits = Depends(get_limits)):
    return {"repository": access.full_name, **reports.repository_usage(db, access.repo_id, limits, pr_limit=pr_limit)}


@router.get("/api/repositories/{repository_id}/reviews", response_model=dict)
def repository_reviews(pr_number: Optional[int] = Query(None, ge=1), status: Optional[str] = Query(None),
                       limit: int = Query(20, ge=1, le=reports.MAX_PAGE), offset: int = Query(0, ge=0),
                       access: RepoAccess = Depends(get_access), db: Session = Depends(get_db)):
    try:
        return reports.list_reviews(db, access.repo_id, pr_number=pr_number, status=status, limit=limit, offset=offset)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/api/repositories/{repository_id}/reviews/{review_id}", response_model=dict)
def repository_review(review_id: uuid.UUID, access: RepoAccess = Depends(get_access), db: Session = Depends(get_db)):
    detail = reports.review_detail(db, access.repo_id, review_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Review not found.")
    return detail


@router.get("/api/repositories/{repository_id}/findings", response_model=dict)
def repository_findings(status: Optional[str] = Query("SUSPECTED"), severity: Optional[str] = Query(None),
                        pr_number: Optional[int] = Query(None, ge=1), limit: int = Query(50, ge=1, le=reports.MAX_PAGE),
                        offset: int = Query(0, ge=0), access: RepoAccess = Depends(get_access), db: Session = Depends(get_db)):
    """Validated findings of one repository (L3). `status=ALL` lists every status, rejected records included."""
    try:
        return reports.list_findings(db, access.repo_id, status=None if status == "ALL" else status, severity=severity,
                                     pr_number=pr_number, limit=limit, offset=offset)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
