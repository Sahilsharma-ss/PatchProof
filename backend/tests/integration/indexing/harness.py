"""Differential-test harness: index a tree from scratch, or maintain it incrementally, and compare canonical dumps."""
from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

from sqlalchemy import select

from app.indexing.canonical import diff_dumps, dump_snapshot
from app.resolution.service import ChangeSet, resolve_incremental
from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import persist_parse_result
from database.models import Snapshot

_n = [0]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                               "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin",
                               "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1"}).stdout.strip()


def init_git(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")


def commit_all(root: Path, message: str = "c") -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


def new_repo_and_main(db, make_repo, sha: str | None = None):
    repo = make_repo()
    snap = Snapshot(repo_id=repo, kind="MAIN", commit_sha=sha or "a" * 40, status="BUILDING")
    db.add(snap)
    db.flush()
    return repo, snap.snapshot_id


def legacy_scan(db, repo, snapshot_id, root: Path):
    """Today's production path minus the scan bookkeeping: parse everything, persist, resolve incrementally."""
    result = ParserManager(repo_root=root).parse_repository()
    stats = persist_parse_result(db, repo, snapshot_id, result, root)
    resolve_incremental(db, repo, snapshot_id,
                        changes=ChangeSet({fid for fid, _ in stats.changed}, bool(stats.added or stats.deleted)))
    return stats


def fresh_dump(db, make_repo, root: Path) -> dict:
    """A from-scratch full index of `root` in its own repository, then its canonical dump."""
    repo, snap = new_repo_and_main(db, make_repo)
    result = ParserManager(repo_root=root).parse_repository()
    persist_parse_result(db, repo, snap, result, root)
    resolve_incremental(db, repo, snap, full=True)
    return dump_snapshot(db, repo, snap)


def assert_equivalent(db, make_repo, repo, snap, root: Path, label: str = "") -> None:
    got = dump_snapshot(db, repo, snap)
    want = fresh_dump(db, make_repo, root)
    diff = diff_dumps(got, want)
    assert not diff, f"incremental != fresh full index {label}\n" + "\n".join(diff)


def engine_index(db, engine, repo, root: Path, **kw):
    """Run the incremental engine on the git workspace `root` at its current HEAD (own sessions, like the worker)."""
    from sqlalchemy.orm import Session
    from app.indexing.engine import index_workspace
    db.commit()
    sha = git(root, "rev-parse", "HEAD")
    out = index_workspace(repo, workspace=root, commit_sha=sha, session_factory=lambda: Session(engine), **kw)
    db.rollback()
    return out


def main_snapshot(db, repo):
    db.rollback()
    return db.scalar(select(Snapshot.snapshot_id).where(Snapshot.repo_id == repo, Snapshot.kind == "MAIN"))
