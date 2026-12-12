"""
Builds one evaluation case as a real repository with a real pull request layer: git history, the indexing engine for MAIN, the
overlay builder for the PR, exactly as the integration tests do. ONLY on the local test database (DATABASE_URL_TEST on
localhost): the case repositories are created and deleted again, so this must never touch the shared database.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from .corpus import Case

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}
PR_NUMBER = 1


def local_engine():
    url = os.getenv("DATABASE_URL_TEST")
    if not url:
        raise SystemExit("DATABASE_URL_TEST is not set: the evaluation builds its cases on the local test database only.")
    host = urlsplit(url.replace("+psycopg", "")).hostname or ""
    if host not in LOCAL_HOSTS:
        raise SystemExit(f"DATABASE_URL_TEST host {host!r} is not local; refusing to create evaluation repositories there.")
    return create_engine(url, future=True, connect_args={"sslmode": os.getenv("DB_SSLMODE", "disable")})


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(code)


@contextlib.contextmanager
def case_world(case: Case, engine):
    """yield (access, pr_number, session_factory, repo_id). Everything is removed afterwards."""
    from app.indexing import overlay
    from app.retrieval import system_access
    from app.services import git_workspace
    from database.models.repository import Repository
    from tests.integration.indexing.harness import commit_all, engine_index, git, init_git

    tmp = Path(tempfile.mkdtemp(prefix=f"pp-eval-{case.id}-"))
    saved = {k: os.environ.get(k) for k in ("WORKSPACE_ROOT", "PATCHPROOF_SOURCE_FETCH")}
    os.environ["WORKSPACE_ROOT"] = str(tmp / "workspaces")
    os.environ["PATCHPROOF_SOURCE_FETCH"] = "off"                 # local clones only: no network during the evaluation
    sf = lambda: Session(engine)                                  # noqa: E731
    repo_id = None
    try:
        with sf() as db:
            n = uuid.uuid4().int % 10**9
            repo = Repository(github_repo_id=-(10**10 + n), repo_name=case.id, full_name=f"eval/{case.id}-{n}",
                              clone_url=f"https://example.invalid/eval/{case.id}.git", visibility="private")
            db.add(repo)
            db.commit()
            repo_id, full_name = repo.repo_id, repo.full_name
        clone = git_workspace.repo_path(full_name)
        init_git(clone)
        _write(clone, case.base)
        commit_all(clone, "base")
        with sf() as db:
            engine_index(db, engine, repo_id, clone)
        pr = tmp / "pr"
        shutil.copytree(clone, pr, ignore=shutil.ignore_patterns(".git"))
        for d in case.deleted:
            (pr / d).unlink()
        _write(pr, case.pr)
        init_git(pr)
        sha = commit_all(pr, "pr")
        git(clone, "fetch", "-q", str(pr), f"HEAD:refs/patchproof/pr/{PR_NUMBER}")
        overlay.build_overlay(repo_id, pr_number=PR_NUMBER, workspace=pr, head_sha=sha, session_factory=sf)
        with sf() as db:
            access = system_access(db, repo_id, reason=f"logic agent evaluation {case.id}")
            db.rollback()
        yield access, PR_NUMBER, sf, repo_id
    finally:
        if repo_id is not None:
            with sf() as db:
                db.execute(delete(Repository).where(Repository.repo_id == repo_id))
                db.commit()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)
