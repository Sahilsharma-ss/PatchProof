from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.authz import freshness, hook as authz_hook
from app.deps import current_user, get_db
from app.services import repo_registry
from app.indexing import queue
from app.services.github_app import get_user_installation_repositories
from database.connection import SessionLocal
from database.models.repository import Repository
from database.models.user import User

router = APIRouter(
    prefix="/api/repositories",
    tags=["Repositories"]
)


@router.get("")
async def get_repositories(user: User = Depends(current_user)):
    # Fetch repositories through the GitHub App installation.
    try:
        repositories = await get_user_installation_repositories(user.github_id)

    except Exception as error:
        print("Repository fetch error:", repr(error))

        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve repositories from GitHub. Check backend logs."
        )

    return {
        "total": len(repositories),
        "repositories": repositories
    }


def _register(user_id, github_user_id: int, selected_repo: dict):
    """Store the repository, link it to the user; returns (repo_id, full_name).
    OWNER only when GitHub's owner record of the repository is the user's own account (freshness.role_for)."""
    owner_id = selected_repo.get("owner_id")
    role = freshness.role_for(None if owner_id is None else owner_id == github_user_id)
    with SessionLocal() as db:
        repo = repo_registry.upsert_repository(db, selected_repo)
        repo_registry.link_user(db, user_id, repo.repo_id, role=role)
        db.commit()
        return repo.repo_id, repo.full_name


@router.post("/{repository_id}/clone", status_code=202)
async def clone_repository(
    repository_id: int,
    user: User = Depends(current_user),
    full: bool = False,
):
    """
    Register the repository and ask the indexing worker to bring it up to date ("Refresh and rescan").

    The request only records the work: a durable job (incremental by default, `?full=true` for an explicit full rebuild) that a
    worker process (`python -m app.indexing.worker`) claims. Repeated clicks coalesce into one queued job; a full request
    supersedes a queued incremental one. Poll GET /{repository_id}/status: `state` is SCANNING while work is queued or running.
    """
    # 1. The repository must be accessible through PatchProof for this user.
    try:
        repositories = await get_user_installation_repositories(user.github_id)
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Could not verify repository access."
        )

    selected_repo = next(
        (repo for repo in repositories if repo["id"] == repository_id),
        None
    )

    if not selected_repo:
        raise HTTPException(
            status_code=403,
            detail="This repository is not accessible through PatchProof."
        )

    # 2. Record the repository and who may see it; 3. enqueue the work (the worker mints its own repository-scoped token).
    repo_id, full_name = await run_in_threadpool(_register, user.user_id, user.github_id, selected_repo)
    job_id = await run_in_threadpool(_enqueue, repo_id, "FULL" if full else "INCREMENTAL", user.user_id)
    message = ("Full rebuild queued." if full else "Refresh queued.") + " A worker will pick it up shortly."

    status = await run_in_threadpool(_status_for, repo_id)
    return {"message": message, "repository": full_name, "job_id": str(job_id), "status": status}


def _enqueue(repo_id, kind: str, user_id):
    with SessionLocal() as db:
        job_id = queue.enqueue(db, repo_id, kind, priority=50, payload={"source": "refresh", "requested_by": str(user_id)})
        db.commit()
        return job_id


def _status_for(repo_id):
    with SessionLocal() as db:
        return repo_registry.get_status(db, db.get(Repository, repo_id))


@router.get("/{repository_id}/status")
def repository_status(
    repository_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Progress and summary for a repository the current user has registered."""
    authz_hook.refresh_link(db, user.user_id, repository_id)
    repo = repo_registry.get_by_github_id(db, repository_id)

    # Same answer for "does not exist" and "not yours": do not reveal which.
    if repo is None or not repo_registry.user_can_access(db, user.user_id, repo.repo_id):
        raise HTTPException(status_code=404, detail="Repository not found.")

    return repo_registry.get_status(db, repo)
