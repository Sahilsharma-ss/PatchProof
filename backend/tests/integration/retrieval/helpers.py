"""Building blocks for retrieval integration tests: users, repositories, snapshots, files."""
from __future__ import annotations

import uuid

from sqlalchemy import delete

from database.models.file import File
from database.models.repository import Repository
from database.models.snapshot import Snapshot
from database.models.user import User
from database.models.user_repository import UserRepository

SHA_A = "a" * 40
SHA_B = "b" * 40


def uniq() -> int:
    return int(uuid.uuid4().int % 10**12)


def add_user(db, login: str = "tester") -> uuid.UUID:
    u = User(github_id=uniq(), github_username=f"{login}-{uniq()}")
    db.add(u)
    db.flush()
    return u.user_id


def add_repo(db, name: str = "demo") -> Repository:
    n = uniq()
    repo = Repository(github_repo_id=n, repo_name=name, full_name=f"test/{name}-{n}",
                      clone_url=f"https://example.invalid/{name}-{n}.git", default_branch="main")
    db.add(repo)
    db.flush()
    db.info["created_repos"].append(repo.repo_id)
    return repo


def link(db, user_id, repo: Repository, role: str = "MEMBER") -> None:
    db.add(UserRepository(user_id=user_id, repo_id=repo.repo_id, role=role))
    db.flush()


def add_main_snapshot(db, repo: Repository, *, status: str = "READY", commit: str = SHA_A) -> Snapshot:
    snap = Snapshot(repo_id=repo.repo_id, kind="MAIN", commit_sha=commit, branch_name="main", status=status)
    db.add(snap)
    db.flush()
    return snap


def add_pr_snapshot(db, repo: Repository, base: Snapshot, *, number: int = 1, head: str = SHA_B) -> Snapshot:
    """A PR overlay snapshot in the same repository (rows that MAIN-scoped reads must never return)."""
    snap = Snapshot(repo_id=repo.repo_id, kind="PR", commit_sha=head, status="READY", pr_number=number,
                    head_sha=head, base_snapshot_id=base.snapshot_id, base_commit_sha=base.commit_sha)
    db.add(snap)
    db.flush()
    return snap


def add_file(db, snap: Snapshot, path: str, *, language: str = "python", parse_status: str = "PARSED",
             parse_error: str | None = None) -> File:
    name = path.rsplit("/", 1)[-1]
    f = File(repo_id=snap.repo_id, snapshot_id=snap.snapshot_id, file_path=path, file_name=name,
             language=language, parse_status=parse_status, parse_error=parse_error)
    db.add(f)
    db.flush()
    return f


def delete_users(session, user_ids) -> None:
    if user_ids:
        session.execute(delete(User).where(User.user_id.in_(user_ids)))
        session.commit()
