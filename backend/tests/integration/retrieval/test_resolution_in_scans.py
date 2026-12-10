"""
R6: reference resolution inside the real scan pipeline (clone -> scan -> persist -> resolve -> publish). Lives next to the
retrieval tests because it needs their real-ingestion fixtures.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.retrieval import read_transaction
from database.connection import SessionLocal
from database.models import File, FunctionCall, Import, Scan, Snapshot
from tests.integration.retrieval.helpers import commit_all, ingest_repo, service, write_files

TREE = {
    "base.py": "class Root:\n    def run(self):\n        return 1\n\n\ndef helper():\n    return 2\n",
    "mid.py": "from base import Root, helper\n\n\nclass Mid(Root):\n    def go(self):\n        self.run()\n        return helper()\n",
    "solo.py": "def lone():\n    return len([])\n",
}


@pytest.fixture()
def repo(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, TREE, "wired")


def last_scans(repo, n=2):
    with SessionLocal() as s:
        return s.scalars(select(Scan).where(Scan.repo_id == repo.repo_id).order_by(Scan.started_at.desc()).limit(n)).all()


def count_status(repo, model, status):
    with SessionLocal() as s:
        col = model.resolution
        return s.scalar(select(func.count()).select_from(model).where(model.repo_id == repo.repo_id, col == status))


def test_a_scan_publishes_facts_together_with_their_resolution(repo):
    (scan,) = last_scans(repo, 1)
    assert scan.status == "COMPLETED"
    assert count_status(repo, FunctionCall, "PENDING") == 0 and count_status(repo, Import, "PENDING") == 0
    stats = scan.resolution_stats["resolvers"]["python"]
    assert stats["dirty_files"] == 3 and stats["stage_a"] is True and stats["files"] == 3
    snap = scan.resolution_stats["snapshot"]
    assert snap["calls"] == {"EXACT": 1, "EXTERNAL": 1, "INFERRED": 1} and snap["imports"] == {"EXACT": 2}
    assert (scan.calls_resolved, scan.calls_unresolved) == (2, 0)           # EXTERNAL is neither resolved nor unresolved


def test_an_unchanged_rescan_does_no_resolution_work(repo):
    repo.ingest_again()
    scan, first = last_scans(repo, 2)
    assert scan.files_unchanged == 3 and scan.resolution_stats["resolvers"]["python"]["dirty_files"] == 0
    assert scan.resolution_stats["resolvers"]["python"]["rows_written"] == {"imports": 0, "calls": 0, "hierarchy_edges": 0}
    assert scan.calls_resolved == first.calls_resolved                    # the counters describe the whole snapshot


def test_editing_a_leaf_re_resolves_only_what_it_can_affect(db, repo):
    write_files(repo.source, {"solo.py": "def lone():\n    return len([1])\n"})
    commit_all(repo.source, "edit solo")
    repo.ingest_again()
    scan, _ = last_scans(repo, 2)
    st = scan.resolution_stats["resolvers"]["python"]
    assert scan.files_updated == 1 and st["dirty_files"] == 1 and st["stage_a"] is False
    assert (scan.calls_resolved, scan.calls_unresolved) == (2, 0)


def test_editing_a_dependency_re_resolves_its_dependents(db, repo):
    write_files(repo.source, {"base.py": "class Root:\n    pass\n\n\ndef helper():\n    return 2\n"})      # run() removed
    commit_all(repo.source, "drop run")
    repo.ingest_again()
    scan, _ = last_scans(repo, 2)
    assert scan.resolution_stats["resolvers"]["python"]["dirty_files"] == 2                        # base.py and mid.py
    assert scan.calls_unresolved == 1                                                               # self.run() in Mid.go is gone
    with read_transaction(db):
        svc = service(db, repo.user_id, repo)
        calls = {c.called_name: c for c in svc.list_file_calls("mid.py").data}
    assert calls["run"].resolution == "UNRESOLVED" and calls["helper"].resolved


def test_a_resolver_failure_does_not_fail_the_scan_and_the_next_scan_heals_it(db, real, tmp_path, monkeypatch):
    from app.services import parse_stage

    def boom(*a, **k):
        raise RuntimeError("resolver bug")

    monkeypatch.setattr(parse_stage, "resolve_incremental", boom)
    repo = ingest_repo(db, tmp_path, real.alice, TREE, "failing")
    (scan,) = last_scans(repo, 1)
    with SessionLocal() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.repo_id == repo.repo_id, Snapshot.kind == "MAIN"))
        files = s.scalar(select(func.count()).select_from(File).where(File.repo_id == repo.repo_id))
    assert (scan.status, snap.status, files) == ("COMPLETED_WITH_ERRORS", "READY", 3)               # facts are published
    assert "reference resolution failed" in scan.error_message and "RuntimeError: resolver bug" in scan.error_message
    assert scan.resolution_stats["error"].startswith("RuntimeError")
    assert count_status(repo, FunctionCall, "PENDING") == 3 and count_status(repo, Import, "PENDING") == 2

    monkeypatch.undo()
    repo.ingest_again()                                         # no file changed: the recorded failure alone triggers the retry
    scan, failed = last_scans(repo, 2)
    assert scan.status == "COMPLETED" and scan.files_unchanged == 3
    # after a recorded resolver failure the whole snapshot is re-resolved (dependents of a failed incremental change may be
    # stale, not just PENDING), so all 3 files are dirty, not only the 2 holding PENDING rows
    assert scan.resolution_stats["resolvers"]["python"]["dirty_files"] == 3
    assert count_status(repo, FunctionCall, "PENDING") == 0 and count_status(repo, Import, "PENDING") == 0


def test_a_failure_halfway_through_leaves_nothing_half_written(db, real, tmp_path, monkeypatch):
    from app.resolution import service as resolution_service

    real_write = resolution_service.write_call_results

    def write_then_fail(*a, **k):
        real_write(*a, **k)
        raise RuntimeError("fails after writing")

    monkeypatch.setattr(resolution_service, "write_call_results", write_then_fail)
    repo = ingest_repo(db, tmp_path, real.alice, TREE, "halfway")
    (scan,) = last_scans(repo, 1)
    assert scan.status == "COMPLETED_WITH_ERRORS"
    # the imports were written before the call writer failed; the savepoint rolled them back with the calls
    assert count_status(repo, Import, "PENDING") == 2 and count_status(repo, FunctionCall, "PENDING") == 3
