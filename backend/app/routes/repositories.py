from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.deps import current_user, get_db
from app.services import repo_registry
from app.services.github_app import create_installation_token, get_user_installation_repositories
from app.services.ingest import ingest_repository, try_begin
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
        repositories = await get_user_installation_repositories(user.github_username)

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


def _register(user_id, selected_repo: dict):
    """Store the repository, link it to the user; returns (repo_id, full_name)."""
    with SessionLocal() as db:
        repo = repo_registry.upsert_repository(db, selected_repo)
        repo_registry.link_user(db, user_id, repo.repo_id)
        db.commit()
        return repo.repo_id, repo.full_name


@router.post("/{repository_id}/clone", status_code=202)
async def clone_repository(
    repository_id: int,
    background: BackgroundTasks,
    user: User = Depends(current_user),
):
    """
    Register the repository and start cloning + scanning it in the background.
    Returns immediately; poll GET /{repository_id}/status for progress.
    Calling it again refreshes the clone and rescans (only changed files are rewritten).
    """
    # 1. The repository must be accessible through PatchProof for this user.
    try:
        repositories = await get_user_installation_repositories(user.github_username)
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

    # 2. A token restricted to this one repository.
    try:
        token_data = await create_installation_token(
            selected_repo["installation_id"],
            repository_ids=[repository_id]
        )
        installation_token = token_data["token"]
    except Exception as error:
        print("Installation token error:", repr(error))
        raise HTTPException(
            status_code=502,
            detail="Could not generate repository access token."
        )

    # 3. Record the repository and who may see it.
    repo_id, full_name = await run_in_threadpool(_register, user.user_id, selected_repo)

    # 4. Clone/update and scan in the background (one job per repository at a time).
    if try_begin(repo_id):
        background.add_task(ingest_repository, repo_id, token=installation_token, begun=True)
        message = "Repository accepted. Cloning and scanning in the background."
    else:
        message = "This repository is already being processed."

    status = await run_in_threadpool(_status_for, repo_id)
    return {"message": message, "repository": full_name, "status": status}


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
    repo = repo_registry.get_by_github_id(db, repository_id)

    # Same answer for "does not exist" and "not yours": do not reveal which.
    if repo is None or not repo_registry.user_can_access(db, user.user_id, repo.repo_id):
        raise HTTPException(status_code=404, detail="Repository not found.")

    return repo_registry.get_status(db, repo)
