"""
Regression (2026-12-05, CityMatch): "Refresh and rescan" ran in a process whose environment lacked sqlglot / tree-sitter-html /
tree-sitter-css. Their extractors could not load, the 33 JavaScript/HTML/CSS files were treated as deleted, MAIN was left with
the 9 asset files and the scan was reported COMPLETED. An extractor that cannot load must stop the scan with nothing written.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.indexing.plan import build_plan
from app.indexing.engine import index_workspace
from app.services.parser.availability import ExtractorUnavailable, guard_extractors
from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import persist_parse_result
from database.connection import SessionLocal
from database.models.file import File
from database.models.snapshot import Scan, Snapshot
from database.models.symbol import Symbol

from .test_step1_pipeline import api, cleanup, commit_all, counts, git, make_user, source_repo, write  # noqa: F401

BROKEN = {"javascript": "ModuleNotFoundError: No module named 'sqlglot'",
          "html": "ModuleNotFoundError: No module named 'tree_sitter_html'",
          "css": "ModuleNotFoundError: No module named 'tree_sitter_css'"}

WEB = {
    "frontend/src/app.js": "import { helper } from './util.js';\nexport function run() { return helper(1); }\n",
    "frontend/src/util.js": "export function helper(x) { return x + 1; }\n",
    "frontend/index.html": "<html><head><link rel=\"stylesheet\" href=\"style.css\"></head><body><script src=\"src/app.js\"></script></body></html>\n",
    "frontend/style.css": "body { color: red; }\n",
}


def break_extractors(monkeypatch, languages=BROKEN):
    real = ParserManager.get_extractor

    def get_extractor(self, language):
        if language in languages:
            self._unavailable[language] = languages[language]
            return None
        return real(self, language)

    monkeypatch.setattr(ParserManager, "get_extractor", get_extractor)


def stored(repo_id):
    with SessionLocal() as s:
        snap = s.scalar(select(Snapshot.snapshot_id).where(Snapshot.repo_id == repo_id, Snapshot.kind == "MAIN"))
        rows = s.execute(select(File.file_path, File.git_blob_sha, File.parse_status).where(File.snapshot_id == snap)).all()
        syms = s.scalar(select(func.count()).select_from(Symbol).where(Symbol.repo_id == repo_id))
        return sorted(tuple(r) for r in rows), syms


def test_refresh_and_rescan_with_unloadable_extractors_changes_nothing_and_fails_loudly(api, make_user, monkeypatch):
    write(api.source, WEB)
    (api.source / "frontend/public").mkdir(parents=True)
    (api.source / "frontend/public/logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    commit_all(api.source, "web app")
    c = api.login(make_user()[0])

    assert c.post(f"/api/repositories/{api.gid}/clone").status_code == 202           # first index, healthy environment

    api.run_worker()
    st = c.get(f"/api/repositories/{api.gid}/status").json()
    assert st["state"] == "READY" and st["last_scan"]["status"] == "COMPLETED"
    with SessionLocal() as s:
        repo_id = s.scalar(select(Snapshot.repo_id).where(Snapshot.commit_sha == git(api.source, "rev-parse", "HEAD")))
    before, syms_before = stored(repo_id)
    languages = {p for p, _, _ in before}
    assert len(before) == 3 + len(WEB) + 1 and syms_before > 0 and "frontend/src/app.js" in languages

    with pytest.MonkeyPatch.context() as broken:                                     # the stale virtualenv
        break_extractors(broken)
        assert c.post(f"/api/repositories/{api.gid}/clone").status_code == 202       # Refresh and rescan
        assert api.run_worker() == ["FAILED"]                                        # refused at once, not retried 5 times

    after, syms_after = stored(repo_id)
    assert after == before, "files were removed or rewritten although no extractor could run"
    assert syms_after == syms_before
    st = c.get(f"/api/repositories/{api.gid}/status").json()
    assert st["counts"]["files"] == len(before)
    last = st["last_scan"]
    assert last["status"] == "FAILED"                                                # not COMPLETED, not "Indexed"
    with SessionLocal() as s:
        msg = s.scalars(select(Scan.error_message).where(Scan.repo_id == repo_id).order_by(Scan.started_at.desc())).first()
    assert "scan refused" in msg and "sqlglot" in msg and "requirements" in msg

    # environment repaired
    assert c.post(f"/api/repositories/{api.gid}/clone").status_code == 202
    api.run_worker()
    again, syms_again = stored(repo_id)
    assert [(p, b) for p, b, _ in again] == [(p, b) for p, b, _ in before] and syms_again == syms_before
    assert c.get(f"/api/repositories/{api.gid}/status").json()["last_scan"]["status"] == "COMPLETED"


def test_first_scan_with_a_broken_extractor_publishes_no_partial_index(api, make_user, monkeypatch):
    write(api.source, WEB)
    commit_all(api.source, "web app")
    break_extractors(monkeypatch)
    c = api.login(make_user()[0])
    assert c.post(f"/api/repositories/{api.gid}/clone").status_code == 202
    assert api.run_worker() == ["FAILED"]
    st = c.get(f"/api/repositories/{api.gid}/status").json()
    assert st["state"] == "FAILED" and st["last_scan"]["status"] == "FAILED"          # nothing was ever published


def test_persist_never_deletes_a_file_that_is_only_unextractable(db, make_repo, tmp_path):
    """Defence in depth: even if a caller skips the guard, 'unsupported' is not 'deleted'."""
    from tests.integration.indexing.harness import commit_all as ca, init_git
    root = tmp_path / "w"
    init_git(root)
    write(root, WEB)
    ca(root)
    repo = make_repo()
    snap = Snapshot(repo_id=repo, kind="MAIN", commit_sha="a" * 40, status="BUILDING")
    db.add(snap)
    db.flush()
    persist_parse_result(db, repo, snap.snapshot_id, ParserManager(repo_root=root, budget=None).parse_repository(), root)
    n = db.scalar(select(func.count()).select_from(File).where(File.snapshot_id == snap.snapshot_id))
    result = ParserManager(repo_root=root, budget=None).parse_repository()
    result.files = [f for f in result.files if not f.relative_path.endswith((".js", ".html", ".css"))]
    result.unsupported = [p for p in WEB]                                           # what a broken environment reports
    stats = persist_parse_result(db, repo, snap.snapshot_id, result, root)
    assert stats.deleted == 0
    assert db.scalar(select(func.count()).select_from(File).where(File.snapshot_id == snap.snapshot_id)) == n


def test_engine_and_plan_refuse_instead_of_planning_deletions(db, engine, make_repo, tmp_path, monkeypatch):
    from sqlalchemy.orm import Session
    from tests.integration.indexing.harness import commit_all as ca, engine_index, init_git, main_snapshot
    root = tmp_path / "w"
    init_git(root)
    write(root, WEB)
    ca(root)
    repo = make_repo()
    db.commit()
    engine_index(db, engine, repo, root)
    sid = main_snapshot(db, repo)
    n = db.scalar(select(func.count()).select_from(File).where(File.snapshot_id == sid))
    gen = db.get(Snapshot, sid).index_generation

    break_extractors(monkeypatch)
    manager = ParserManager(repo_root=root, budget=None)
    with pytest.raises(ExtractorUnavailable):
        build_plan(db, repo, sid, manager, root)
    with pytest.raises(ExtractorUnavailable):
        index_workspace(repo, workspace=root, commit_sha=git(root, "rev-parse", "HEAD"), session_factory=lambda: Session(engine))
    db.rollback()
    assert db.scalar(select(func.count()).select_from(File).where(File.snapshot_id == sid)) == n
    assert db.get(Snapshot, sid).index_generation == gen


def test_guard_rules():
    guard_extractors({}, [], [])                                                      # nothing wrong
    guard_extractors({"cobol": "no extractor registered"}, ["a.cbl"], ["b.py"])       # never indexed: skipped quietly
    with pytest.raises(ExtractorUnavailable, match="sqlglot"):
        guard_extractors({"javascript": "ModuleNotFoundError: No module named 'sqlglot'"}, ["a.js"], [])
    with pytest.raises(ExtractorUnavailable, match="cannot be extracted"):
        guard_extractors({"cobol": "no extractor registered"}, ["a.cbl"], ["a.cbl"])  # an indexed file lost its extractor
