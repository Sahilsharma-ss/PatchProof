"""S6: pull_request webhooks, the PR_OVERLAY handler and worker mapping, and the git checkout of a pull request head."""
import contextlib
import json
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.indexing import engine as eng
from app.indexing import overlay, queue, webhooks
from app.services import git_workspace
from database.models import Repository

from .harness import commit_all, engine_index, git, init_git
from .test_s6_overlay import clone_tree, indexed, make_tree, pr_snapshot, repo, sf, write  # noqa: F401  (fixtures)
from tests.integration.conftest import SAMPLE_TREE


_RUN = uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def _clean_ledger(engine):
    yield
    with Session(engine) as s:
        s.execute(text("DELETE FROM webhook_deliveries WHERE delivery_id LIKE :p"), {"p": f"{_RUN}-%"})
        s.commit()


def deliver(db, repo, did, action, number=5, base="main", **extra):
    row = db.get(Repository, repo)
    row.default_branch = "main"
    db.commit()
    payload = {"action": action, "number": number, "repository": {"id": row.github_repo_id},
               "pull_request": {"number": number, "base": {"ref": base}, "head": {"sha": "c" * 40}}, **extra}
    return webhooks.handle_delivery(db, delivery_id=f"{_RUN}-{did}", event="pull_request", body=json.dumps(payload).encode(), payload=payload)


def pr_jobs(db, repo):
    db.rollback()
    return db.execute(text("SELECT lane, status, payload FROM index_jobs WHERE repo_id = :r AND kind = 'PR_OVERLAY' ORDER BY lane"),
                      {"r": repo}).all()


def test_pull_request_events_enqueue_one_job_per_pr_lane(db, repo):
    assert deliver(db, repo, "p1", "opened")["status"] == "enqueued_pr"
    assert deliver(db, repo, "p2", "synchronize")["status"] == "enqueued_pr"      # coalesces with the queued job
    assert deliver(db, repo, "p3", "opened", number=6)["status"] == "enqueued_pr"
    jobs = pr_jobs(db, repo)
    assert [j.lane for j in jobs] == ["PR:5", "PR:6"]
    assert jobs[0].payload["pr_number"] == 5 and jobs[0].payload["action"] == "sync"


def test_ignored_pull_request_events(db, repo):
    assert deliver(db, repo, "i1", "opened", base="release")["status"] == "ignored_untracked_base"
    assert deliver(db, repo, "i2", "labeled")["status"] == "ignored_pr_action"
    assert deliver(db, repo, "i3", "edited")["status"] == "ignored_pr_action"                 # title/body only
    assert deliver(db, repo, "i4", "edited", changes={"base": {"ref": {"from": "x"}}})["status"] == "enqueued_pr"
    assert deliver(db, repo, "i5", "opened", number=0)["status"] == "ignored_malformed"
    assert deliver(db, repo, "i6", "opened", number=True)["status"] == "ignored_malformed"
    p = {"action": "opened", "number": 1, "repository": {"id": 99999999}}
    assert webhooks.handle_delivery(db, delivery_id=f"{_RUN}-i7", event="pull_request", body=b"{}", payload=p)["status"] == "unknown_repo"
    assert [j.lane for j in pr_jobs(db, repo)] == ["PR:5"]


def test_close_after_open_wins_and_reopen_after_close_wins(db, repo):
    deliver(db, repo, "c1", "opened")
    deliver(db, repo, "c2", "closed")
    assert pr_jobs(db, repo)[0].payload["action"] == "closed"
    deliver(db, repo, "c3", "reopened")
    assert pr_jobs(db, repo)[0].payload["action"] == "sync"
    assert len(pr_jobs(db, repo)) == 1


def test_closed_for_a_pr_on_an_untracked_base_still_cleans_up(db, repo):
    assert deliver(db, repo, "x1", "closed", base="release")["status"] == "enqueued_pr_close"


@pytest.fixture()
def wired(engine, monkeypatch):
    import database.connection as conn
    monkeypatch.setattr(conn, "SessionLocal", lambda: Session(engine))


def claim_pr(db, repo, number, action="sync"):
    db.execute(text("UPDATE index_jobs SET status = 'SUCCEEDED', lease_owner = NULL, lease_expires_at = NULL "
                    "WHERE repo_id = :r AND status = 'RUNNING'"), {"r": repo})
    queue.enqueue(db, repo, "PR_OVERLAY", lane=f"PR:{number}", payload={"pr_number": number, "action": action})
    db.commit()
    return queue.claim(db, "w", kinds=["PR_OVERLAY"])


def test_handler_builds_then_closing_deletes_the_layer(db, engine, repo, indexed, tmp_path, wired, monkeypatch):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"new.py": "def n():\n    return 1\n"})
    commit_all(pr)
    monkeypatch.setattr(eng, "_sync_pr", lambda claim, number: contextlib.nullcontext((pr, "d" * 40)))
    eng.handle_pr_overlay(claim_pr(db, repo, 5))
    assert pr_snapshot(db, repo, 5) is not None
    assert db.execute(text("SELECT head_sha FROM snapshots WHERE repo_id = :r AND kind = 'PR'"), {"r": repo}).scalar() == "d" * 40
    eng.handle_pr_overlay(claim_pr(db, repo, 5, "closed"))
    assert pr_snapshot(db, repo, 5) is None


def test_handler_retries_when_main_moves_and_gives_up_after_the_limit(db, engine, repo, indexed, tmp_path, wired, monkeypatch):
    pr = clone_tree(indexed, tmp_path / "pr")
    monkeypatch.setattr(eng, "_sync_pr", lambda claim, number: contextlib.nullcontext((pr, "d" * 40)))
    calls = []
    real = overlay.build_overlay

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) < 3:
            raise overlay.StaleBase("moved")
        return real(*a, **kw)

    monkeypatch.setattr(overlay, "build_overlay", flaky)
    eng.handle_pr_overlay(claim_pr(db, repo, 5))
    assert len(calls) == 3 and pr_snapshot(db, repo, 5) is not None

    def always(*a, **kw):
        raise overlay.StaleBase("moved")
    monkeypatch.setattr(overlay, "build_overlay", always)
    with pytest.raises(overlay.StaleBase):
        eng.handle_pr_overlay(claim_pr(db, repo, 6), retries=2)


def test_untrusted_main_hands_off_to_a_full_rebuild(db, engine, repo, indexed, tmp_path, wired, monkeypatch):
    pr = clone_tree(indexed, tmp_path / "pr")
    db.execute(text("UPDATE snapshots SET tree_digest = 'bogus' WHERE repo_id = :r AND kind = 'MAIN'"), {"r": repo})
    db.commit()
    monkeypatch.setattr(eng, "_sync_pr", lambda claim, number: contextlib.nullcontext((pr, "d" * 40)))
    with pytest.raises(overlay.BaseUntrusted):
        eng.handle_pr_overlay(claim_pr(db, repo, 5))
    db.rollback()
    assert db.execute(text("SELECT count(*) FROM index_jobs WHERE repo_id = :r AND kind = 'FULL' AND status = 'QUEUED'"), {"r": repo}).scalar() == 1


def test_bad_payload_is_rejected_and_worker_maps_the_kind():
    from app.indexing.worker import default_handlers
    assert default_handlers()["PR_OVERLAY"] is eng.handle_pr_overlay
    with pytest.raises(ValueError):
        eng.handle_pr_overlay(queue.Claim(job_id=None, repo_id=None, kind="PR_OVERLAY", lane="PR:1", fence=1, attempts=1,
                                          max_attempts=5, target_ref=None, target_sha=None, payload={"pr_number": "5"}, worker_id="w"))


# ---------------------------------------------------------------- git: checkout of refs/pull/<n>/head

def test_checkout_pull_request_uses_a_separate_worktree_and_cleans_up(tmp_path):
    origin = make_tree(tmp_path / "origin", SAMPLE_TREE)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(origin, "checkout", "-q", "-b", "feature")
    write(origin, {"added.py": "def a():\n    return 1\n"})
    sha = commit_all(origin)
    git(origin, "update-ref", "refs/pull/9/head", sha)
    git(origin, "checkout", "-q", "main")
    main_head = git(clone, "rev-parse", "HEAD")

    with git_workspace.checkout_pull_request(clone, 9) as (path, got):
        assert got == sha and (path / "added.py").is_file()
        assert path != clone and not (clone / "added.py").exists()          # the main working tree is untouched
        assert git(clone, "rev-parse", "HEAD") == main_head
    assert not path.exists()
    assert len(git(clone, "worktree", "list").splitlines()) == 1


def test_checkout_rejects_bad_numbers_and_missing_pulls(tmp_path):
    origin = make_tree(tmp_path / "origin", SAMPLE_TREE)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    for bad in (0, -1, "5; rm -rf", True):
        with pytest.raises(git_workspace.GitSyncError):
            with git_workspace.checkout_pull_request(clone, bad):
                pass
    with pytest.raises(git_workspace.GitSyncError):
        with git_workspace.checkout_pull_request(clone, 77):
            pass
