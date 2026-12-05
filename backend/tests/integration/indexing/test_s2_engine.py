"""S2: plan, delta parse, compare-and-swap apply, fencing, retry policy; differential against a fresh full index."""
import os

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.indexing import queue
from app.indexing.canonical import dump_snapshot
from app.indexing.engine import StaleBase, index_workspace
from app.indexing.plan import MAX_RETRIES
from database.models import File, Snapshot

from .edits import Project
from .harness import (assert_equivalent, commit_all, engine_index, git, init_git, main_snapshot, new_repo_and_main)
from tests.integration.conftest import SAMPLE_TREE

SEEDS = int(os.getenv("DIFF_SEEDS", "6"))
STEPS = int(os.getenv("DIFF_STEPS", "6"))


@pytest.fixture()
def workspace(tmp_path):
    root = tmp_path / "ws"
    init_git(root)
    return root


@pytest.fixture()
def repo(db, make_repo):
    rid = make_repo()
    db.commit()
    return rid


def write(root, files):
    import textwrap
    for rel, code in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(code))


def check(db, make_repo, repo, root, label=""):
    assert_equivalent(db, make_repo, repo, main_snapshot(db, repo), root, label)


def test_first_index_equals_a_fresh_full_index_and_publishes_digest_and_generation(db, engine, make_repo, repo, workspace):
    write(workspace, SAMPLE_TREE)
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert out.added == 3 and out.parsed == 3 and out.generation == 1
    check(db, make_repo, repo, workspace)
    snap = db.get(Snapshot, main_snapshot(db, repo))
    assert snap.status == "READY" and snap.index_generation == 1 and snap.tree_digest and snap.commit_sha == out.commit_sha


def test_no_change_push_parses_nothing_and_writes_no_facts(db, engine, make_repo, repo, workspace):
    write(workspace, SAMPLE_TREE)
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    before = dump_snapshot(db, repo, main_snapshot(db, repo))
    stamps = dict(db.execute(text("SELECT file_path, updated_at FROM files WHERE repo_id = :r"), {"r": repo}).all())
    commit_all(workspace, "empty commit")
    out = engine_index(db, engine, repo, workspace)
    assert out.parsed == 0 and out.unchanged == 3 and out.persist.added == out.persist.updated == 0
    assert dump_snapshot(db, repo, main_snapshot(db, repo)) == before
    assert dict(db.execute(text("SELECT file_path, updated_at FROM files WHERE repo_id = :r"), {"r": repo}).all()) == stamps
    assert db.get(Snapshot, main_snapshot(db, repo)).commit_sha == out.commit_sha


def test_modify_delete_rename_add_are_classified_and_only_the_delta_is_parsed(db, engine, make_repo, repo, workspace):
    write(workspace, SAMPLE_TREE)
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    write(workspace, {"pricing.py": SAMPLE_TREE["pricing.py"] + "\ndef extra():\n    return 1\n"})
    (workspace / "tests/test_pricing.py").rename(workspace / "tests/test_pricing_renamed.py")
    write(workspace, {"new_mod.py": "def fresh():\n    return 2\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert (out.added, out.modified, out.deleted, out.unchanged) == (2, 1, 1, 1)      # rename = delete + add
    assert out.parsed == 3
    check(db, make_repo, repo, workspace)


@pytest.mark.parametrize("seed", range(SEEDS))
def test_engine_matches_fresh_index_after_random_edits(db, engine, make_repo, repo, workspace, seed):
    proj = Project(seed)
    proj.write(workspace)
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    ops = []
    for i in range(STEPS):
        ops.append(proj.step())
        proj.write(workspace)
        commit_all(workspace, f"s{i}")
        engine_index(db, engine, repo, workspace)
        check(db, make_repo, repo, workspace, f"(seed {seed}, step {i + 1}, ops {ops})")


def test_stale_plan_is_refused_by_compare_and_swap_and_changes_nothing(db, engine, make_repo, repo, workspace, monkeypatch):
    write(workspace, SAMPLE_TREE)
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    before = dump_snapshot(db, repo, main_snapshot(db, repo))
    write(workspace, {"pricing.py": "def apply_discount(a):\n    return a\n"})
    commit_all(workspace)

    import app.indexing.engine as eng
    real = eng._lock_snapshot

    def racing(db_, snapshot_id, expected):
        with Session(engine) as other:                         # another publication wins the race
            other.execute(text("UPDATE snapshots SET index_generation = index_generation + 1 WHERE snapshot_id = :s"),
                          {"s": snapshot_id})
            other.commit()
        return real(db_, snapshot_id, expected)

    monkeypatch.setattr(eng, "_lock_snapshot", racing)
    with pytest.raises(StaleBase):
        engine_index(db, engine, repo, workspace)
    monkeypatch.undo()
    assert dump_snapshot(db, repo, main_snapshot(db, repo)) == before
    assert engine_index(db, engine, repo, workspace).modified == 1              # a fresh plan succeeds
    check(db, make_repo, repo, workspace)


def test_publication_is_fenced_by_the_job_lease(db, engine, make_repo, repo, workspace):
    write(workspace, SAMPLE_TREE)
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    before = dump_snapshot(db, repo, main_snapshot(db, repo))
    write(workspace, {"pricing.py": "def apply_discount(a):\n    return a\n"})
    commit_all(workspace)
    queue.enqueue(db, repo, "INCREMENTAL")
    db.commit()
    old = queue.claim(db, "w-old", lease_seconds=0.2)
    import time
    time.sleep(0.35)                                                            # the worker stalls past its lease
    with pytest.raises(queue.LeaseLost):
        engine_index(db, engine, repo, workspace, claim=old)
    assert dump_snapshot(db, repo, main_snapshot(db, repo)) == before, "an expired worker must not publish"
    assert db.get(Snapshot, main_snapshot(db, repo)).index_generation == 1


def test_transient_failures_are_retried_a_bounded_number_of_times_but_syntax_errors_are_not(db, engine, make_repo, repo, workspace):
    write(workspace, SAMPLE_TREE)
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)

    def mark(path, error, attempts, status="FAILED"):
        db.execute(text("UPDATE files SET parse_status = :s, parse_error = :e, parse_attempts = :a, content_hash = NULL "
                        "WHERE repo_id = :r AND file_path = :p"), {"s": status, "e": error, "a": attempts, "r": repo, "p": path})
        db.commit()

    mark("checkout.py", "ExtractionTimeout: took too long", 1)
    out = engine_index(db, engine, repo, workspace)
    assert out.retried == 1 and out.parsed == 1                                  # same blob, retried
    assert db.scalar(select(File.parse_status).where(File.repo_id == repo, File.file_path == "checkout.py")) == "PARSED"
    mark("checkout.py", "ExtractionTimeout: took too long", MAX_RETRIES)
    assert engine_index(db, engine, repo, workspace).retried == 0                # attempts exhausted
    mark("checkout.py", "SyntaxError: unrecoverable", 0)
    assert engine_index(db, engine, repo, workspace).retried == 0                # deterministic: not retried
    db.execute(text("UPDATE files SET parser_version = 0 WHERE repo_id = :r AND file_path = 'checkout.py'"), {"r": repo})
    db.commit()
    assert engine_index(db, engine, repo, workspace).retried == 1                # a newer parser retries anything
    check(db, make_repo, repo, workspace)


def test_hostile_file_times_out_once_per_attempt_while_the_rest_is_indexed(db, engine, make_repo, repo, workspace, monkeypatch):
    monkeypatch.setenv("PARSER_ISOLATION", "on")
    monkeypatch.setenv("PARSER_FILE_TIMEOUT_SECONDS", "1.5")
    write(workspace, {"ok.js": "export function ok() { return 1; }\n"})
    (workspace / "hostile.jsx").write_text(">" + "x&" * 40_000 + ">\n" * 1)
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert out.persist.failed and "hostile.jsx" in out.persist.failed[0][0]
    assert out.extraction.get("timeouts", 0) + out.extraction.get("crashes", 0) >= 1
    names = set(db.scalars(select(File.file_path).where(File.repo_id == repo, File.parse_status == "PARSED")))
    assert "ok.js" in names
    for attempt in range(MAX_RETRIES + 1):
        engine_index(db, engine, repo, workspace)
    attempts = db.scalar(select(File.parse_attempts).where(File.repo_id == repo, File.file_path == "hostile.jsx"))
    assert attempts <= MAX_RETRIES + 1
    out = engine_index(db, engine, repo, workspace)
    assert out.retried == 0, "after MAX_RETRIES the file is left alone until its bytes or the parser change"
