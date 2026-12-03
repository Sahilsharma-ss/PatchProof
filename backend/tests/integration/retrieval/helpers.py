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


def add_symbol(db, file: File, qualified_name: str, *, symbol_type: str = "FUNCTION", start: int = 1, end: int = 2):
    from database.models.symbol import Symbol
    sym = Symbol(repo_id=file.repo_id, file_id=file.file_id, symbol_name=qualified_name.rsplit(".", 1)[-1],
                 qualified_name=qualified_name, symbol_type=symbol_type, start_line=start, end_line=end)
    db.add(sym)
    db.flush()
    return sym


def delete_users(session, user_ids) -> None:
    if user_ids:
        session.execute(delete(User).where(User.user_id.in_(user_ids)))
        session.commit()


# ------------------------------------------------------------ real ingestion fixtures

import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, check=True, capture_output=True, text=True)
    return r.stdout.strip()


def write_files(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(textwrap.dedent(content), encoding="utf-8")


def commit_all(root: Path, message: str = "c") -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


@dataclass
class Ingested:
    user_id: uuid.UUID
    repo: Repository
    source: Path
    workspace: Path

    @property
    def github_repo_id(self) -> int:
        return self.repo.github_repo_id

    @property
    def repo_id(self):
        return self.repo.repo_id

    def head(self) -> str:
        return git(self.source, "rev-parse", "HEAD")

    def ingest_again(self) -> None:
        from app.services import ingest
        ingest.ingest_repository(self.repo_id, workspace=self.workspace)


def ingest_repo(db, tmp_path: Path, user_id, files: dict, name: str = "demo", *, clone_url: str | None = None) -> Ingested:
    """Create a local git 'remote', register it for the user, and run the real ingestion pipeline."""
    from app.services import git_workspace, ingest

    source = tmp_path / f"src-{name}-{uniq()}"
    source.mkdir(parents=True)
    git(source, "init", "-q", "-b", "main")
    write_files(source, files)
    commit_all(source, "initial")

    repo = add_repo(db, name)
    repo.clone_url = clone_url if clone_url is not None else str(source)
    link(db, user_id, repo, "OWNER")
    db.commit()

    workspace = git_workspace.repo_path(repo.full_name)
    ingest.ingest_repository(repo.repo_id, workspace=workspace)
    return Ingested(user_id=user_id, repo=repo, source=source, workspace=workspace)


# Files with known parse outcomes: 3 clean, 2 PARTIAL (recovered), 1 FAILED.
ALPHA_TREE = {
    "pricing.py": """
        def apply_discount(price, pct):
            return price * (1 - pct / 100)

        class Cart:
            def total(self, items):
                return sum(items)
    """,
    "checkout.py": """
        from pricing import apply_discount

        def checkout(price):
            return apply_discount(price, 10)
    """,
    "tests/test_pricing.py": """
        from pricing import apply_discount

        def test_discount():
            assert apply_discount(100, 10) == 90
    """,
    "legacy.py": "def old():\n    print 'hello'\n    return 1\n\ndef after_old():\n    return helper()\n",
    "view.jsx": (
        "export function Ok() { return 1; }\n"
        "export function Label() {\n  return <div>Distance & Travel</div>;\n}\n"
        "export function AfterBroken() { return helper(); }\n"
    ),
    "bad.py": "def (:\n",
}

# Same file name as ALPHA's, different content (for cross-repository isolation tests).
BETA_TREE = {"pricing.py": "def other_function():\n    return 0\n"}


# ----------------------------------------------------------------------- shared test support

from sqlalchemy import event  # noqa: E402


class StatementCounter:
    """Counts SQL statements issued on an engine while active."""

    def __init__(self, engine):
        self.engine, self.count = engine, 0

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._hit)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._hit)

    def _hit(self, *args, **kwargs):
        self.count += 1


def service(db, user_id, ingested):
    from app.retrieval import RetrievalService, authorize_repository
    return RetrievalService(db, authorize_repository(db, user_id, ingested.github_repo_id))


def url(ingested, tail: str) -> str:
    return f"/api/repositories/{ingested.github_repo_id}/{tail}"
