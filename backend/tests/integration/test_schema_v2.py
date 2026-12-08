"""Integration tests for the v2 schema, persistence and PR-overlay functions."""
from __future__ import annotations

import subprocess
import uuid

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import persist_parse_result
from database.models import (
    File, FunctionCall, Import, Parameter, Relationship, Repository, Scan, Snapshot,
    Symbol, UnresolvedReference, Variable,
)

from .conftest import SAMPLE_TREE

ALL_CONTENT_TABLES = (File, Symbol, Parameter, Variable, Import, FunctionCall,
                      Relationship, UnresolvedReference)


# ------------------------------------------------------------------ helpers

def count(db, model, **where) -> int:
    q = select(func.count()).select_from(model)
    for k, v in where.items():
        q = q.where(getattr(model, k) == v)
    return db.scalar(q)


def make_main(db, repo_id, sha="a" * 40) -> Snapshot:
    snap = Snapshot(repo_id=repo_id, kind="MAIN", commit_sha=sha, status="BUILDING")
    db.add(snap)
    db.flush()
    return snap


def scan(db, repo_id, snapshot_id, root, **kw):
    result = ParserManager(repo_root=root).parse_repository()
    return persist_parse_result(db, repo_id, snapshot_id, result, root, **kw)


def file_id(db, snapshot_id, path):
    return db.scalar(select(File.file_id).where(
        File.snapshot_id == snapshot_id, File.file_path == path))


def symbol_id(db, snapshot_id, qualified_name):
    return db.scalar(
        select(Symbol.symbol_id)
        .join(File, (File.repo_id == Symbol.repo_id) & (File.file_id == Symbol.file_id))
        .where(File.snapshot_id == snapshot_id, Symbol.qualified_name == qualified_name))


def make_pr_layer(db, repo_id, main, pr_number=1, head="b" * 40) -> Snapshot:
    pr = Snapshot(repo_id=repo_id, kind="PR", commit_sha=head, base_snapshot_id=main.snapshot_id,
                  base_commit_sha=main.commit_sha, pr_number=pr_number, head_sha=head,
                  status="READY")
    db.add(pr)
    db.flush()
    return pr


def effective_paths(db, snapshot_id) -> dict[str, uuid.UUID]:
    rows = db.execute(text("SELECT file_path, snapshot_id FROM effective_files(:s)"),
                      {"s": snapshot_id}).all()
    return {p: s for p, s in rows}


# ------------------------------------------------------------------ scanning

def test_full_scan_populates_tables(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(SAMPLE_TREE)

    stats = scan(db, repo, main.snapshot_id, root)

    assert stats.added == 3 and not stats.failed
    assert count(db, File, snapshot_id=main.snapshot_id) == 3
    assert count(db, Symbol, repo_id=repo) >= 4          # function, class, method, test
    assert count(db, Import, repo_id=repo) >= 2
    assert count(db, FunctionCall, repo_id=repo) >= 2

    # Facts start unresolved; nothing has resolved them yet.
    assert db.scalar(select(func.count()).select_from(FunctionCall).where(
        FunctionCall.repo_id == repo, FunctionCall.resolution != "PENDING")) == 0

    flags = dict(db.execute(select(File.file_path, File.is_test).where(
        File.snapshot_id == main.snapshot_id)).all())
    assert flags == {"pricing.py": False, "checkout.py": False, "tests/test_pricing.py": True}

    # Promoted columns are real columns, not buried in JSON.
    sym = db.scalar(select(Symbol).where(Symbol.repo_id == repo,
                                         Symbol.symbol_name == "apply_discount"))
    assert sym.body_hash and sym.complexity is not None and sym.start_line


def test_git_blob_sha_matches_git(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(SAMPLE_TREE)
    scan(db, repo, main.snapshot_id, root)

    expected = subprocess.run(["git", "hash-object", "pricing.py"], cwd=root,
                              capture_output=True, text=True, check=True).stdout.strip()
    got = db.scalar(select(File.git_blob_sha).where(
        File.snapshot_id == main.snapshot_id, File.file_path == "pricing.py"))
    assert got == expected


def test_rescan_unchanged_writes_nothing(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(SAMPLE_TREE)
    scan(db, repo, main.snapshot_id, root)

    before = {m.__tablename__: count(db, m, repo_id=repo) for m in ALL_CONTENT_TABLES}
    ids_before = set(db.scalars(select(Symbol.symbol_id).where(Symbol.repo_id == repo)))

    stats = scan(db, repo, main.snapshot_id, root)

    assert (stats.added, stats.updated, stats.deleted) == (0, 0, 0)
    assert stats.unchanged == 3
    after = {m.__tablename__: count(db, m, repo_id=repo) for m in ALL_CONTENT_TABLES}
    assert before == after
    assert ids_before == set(db.scalars(select(Symbol.symbol_id).where(Symbol.repo_id == repo)))


def test_modified_file_marks_inbound_links_pending(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(SAMPLE_TREE)
    scan(db, repo, main.snapshot_id, root)

    # Pretend the (not yet written) resolver linked checkout() -> apply_discount().
    target = symbol_id(db, main.snapshot_id, "apply_discount")
    call = db.scalar(select(FunctionCall).where(
        FunctionCall.repo_id == repo, FunctionCall.called_name == "apply_discount",
        FunctionCall.source_file_id == file_id(db, main.snapshot_id, "checkout.py")))
    call.target_symbol_id, call.resolution, call.evidence = target, "EXACT", {"v": 1, "method": "test"}
    imp = db.scalar(select(Import).where(
        Import.repo_id == repo, Import.file_id == file_id(db, main.snapshot_id, "checkout.py")))
    imp.target_file_id, imp.resolution, imp.evidence = (
        file_id(db, main.snapshot_id, "pricing.py"), "EXACT", {"v": 1, "method": "test"})
    db.flush()

    # Change pricing.py.
    write_tree({"pricing.py": """
        def apply_discount(price, pct):
            return max(0, price * (1 - pct / 100))
    """}, root=root)
    stats = scan(db, repo, main.snapshot_id, root)
    assert stats.updated == 1 and stats.unchanged == 2

    db.refresh(call)
    db.refresh(imp)
    assert call.target_symbol_id is None and call.resolution == "PENDING"
    assert imp.target_file_id is None and imp.resolution == "PENDING"
    # The class that no longer exists is gone; the symbol that stayed kept its identity.
    assert symbol_id(db, main.snapshot_id, "Cart") is None
    assert symbol_id(db, main.snapshot_id, "apply_discount") == target


def test_deleted_file_is_hard_deleted(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(SAMPLE_TREE)
    scan(db, repo, main.snapshot_id, root)

    (root / "checkout.py").unlink()
    stats = scan(db, repo, main.snapshot_id, root)

    assert stats.deleted == 1
    assert file_id(db, main.snapshot_id, "checkout.py") is None
    assert symbol_id(db, main.snapshot_id, "checkout") is None
    assert count(db, FunctionCall, repo_id=repo, called_name="apply_discount") == 1  # test file's call only


def test_parse_failure_is_recorded_and_changed_file_loses_its_stale_facts(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(SAMPLE_TREE)
    scan(db, repo, main.snapshot_id, root)
    good_symbols = count(db, Symbol, repo_id=repo)

    write_tree({"broken_new.py": "def oops(:\n    pass\n",
                "pricing.py": "def apply_discount(:\n"}, root=root)
    stats = scan(db, repo, main.snapshot_id, root)

    failed = {p for p, _ in stats.failed}
    assert failed == {"broken_new.py", "pricing.py"}

    new = db.scalar(select(File).where(File.snapshot_id == main.snapshot_id,
                                       File.file_path == "broken_new.py"))
    assert new.parse_status == "FAILED" and new.parse_error
    assert count(db, Symbol, file_id=new.file_id) == 0

    old = db.scalar(select(File).where(File.snapshot_id == main.snapshot_id,
                                       File.file_path == "pricing.py"))
    # The bytes changed and no longer parse: the previous facts must not stay presented as current (docs/22, A).
    assert old.parse_status == "FAILED"
    assert symbol_id(db, main.snapshot_id, "apply_discount") is None
    assert count(db, Symbol, repo_id=repo) < good_symbols


# ------------------------------------------------------------------ isolation & constraints

def test_two_repositories_with_identical_files_stay_separate(db, make_repo, write_tree):
    repo_a, repo_b = make_repo("a"), make_repo("b")
    main_a, main_b = make_main(db, repo_a), make_main(db, repo_b)
    root = write_tree(SAMPLE_TREE)

    scan(db, repo_a, main_a.snapshot_id, root)
    scan(db, repo_b, main_b.snapshot_id, root)

    assert count(db, File, repo_id=repo_a) == count(db, File, repo_id=repo_b) == 3
    assert count(db, Symbol, repo_id=repo_a) == count(db, Symbol, repo_id=repo_b) > 0
    a_files = set(db.scalars(select(File.file_id).where(File.repo_id == repo_a)))
    b_symbol_files = set(db.scalars(select(Symbol.file_id).where(Symbol.repo_id == repo_b)))
    assert not (a_files & b_symbol_files)


def test_composite_fk_blocks_cross_repository_links(db, make_repo, write_tree):
    repo_a, repo_b = make_repo("a"), make_repo("b")
    main_a, main_b = make_main(db, repo_a), make_main(db, repo_b)
    root = write_tree(SAMPLE_TREE)
    scan(db, repo_a, main_a.snapshot_id, root)
    scan(db, repo_b, main_b.snapshot_id, root)
    db.commit()

    a_file = file_id(db, main_a.snapshot_id, "pricing.py")
    with pytest.raises(IntegrityError):
        # A symbol claiming repo B but living in repo A's file.
        db.execute(text("""INSERT INTO symbols (repo_id, file_id, symbol_name, qualified_name, symbol_type)
                           VALUES (:r, :f, 'x', 'x', 'FUNCTION')"""),
                   {"r": repo_b, "f": a_file})
    db.rollback()

    a_sym = symbol_id(db, main_a.snapshot_id, "apply_discount")
    b_file = file_id(db, main_b.snapshot_id, "checkout.py")
    with pytest.raises(IntegrityError):
        # A call in repo B resolved to a symbol of repo A.
        db.execute(text("""INSERT INTO function_calls (repo_id, source_file_id, called_name, target_symbol_id)
                           VALUES (:r, :f, 'x', :t)"""),
                   {"r": repo_b, "f": b_file, "t": a_sym})
    db.rollback()


def test_status_vocabulary_is_enforced(db, make_repo):
    repo = make_repo()
    with pytest.raises(IntegrityError):
        db.execute(text("""INSERT INTO snapshots (repo_id, kind, commit_sha, status)
                           VALUES (:r, 'MAIN', :c, 'RUNNING')"""), {"r": repo, "c": "a" * 40})
    db.rollback()


def test_one_main_snapshot_per_repository(db, make_repo):
    repo = make_repo()
    make_main(db, repo)
    with pytest.raises(IntegrityError):
        make_main(db, repo, sha="c" * 40)
    db.rollback()


def test_one_running_scan_per_snapshot(db, make_repo):
    repo = make_repo()
    main = make_main(db, repo)
    db.add(Scan(repo_id=repo, snapshot_id=main.snapshot_id, scan_type="FULL",
                status="RUNNING", to_commit_sha="a" * 40))
    db.flush()
    db.add(Scan(repo_id=repo, snapshot_id=main.snapshot_id, scan_type="FULL",
                status="RUNNING", to_commit_sha="a" * 40))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_pr_layer_may_not_overlay_another_repositorys_snapshot(db, make_repo):
    repo_a, repo_b = make_repo("a"), make_repo("b")
    main_a = make_main(db, repo_a)
    with pytest.raises(IntegrityError):
        make_pr_layer(db, repo_b, main_a)
    db.rollback()


def test_duplicate_pr_webhook_cannot_build_layer_twice(db, make_repo):
    repo = make_repo()
    main = make_main(db, repo)
    make_pr_layer(db, repo, main, pr_number=7, head="d" * 40)
    with pytest.raises(IntegrityError):
        make_pr_layer(db, repo, main, pr_number=7, head="d" * 40)
    db.rollback()


# ------------------------------------------------------------------ cascades

def test_deleting_a_repository_leaves_no_rows(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    scan(db, repo, main.snapshot_id, write_tree(SAMPLE_TREE))
    db.add(Scan(repo_id=repo, snapshot_id=main.snapshot_id, scan_type="FULL",
                status="COMPLETED", to_commit_sha="a" * 40))
    db.flush()

    db.execute(delete(Repository).where(Repository.repo_id == repo))
    for model in (*ALL_CONTENT_TABLES, Snapshot, Scan):
        assert count(db, model, repo_id=repo) == 0, model.__tablename__


# ------------------------------------------------------------------ PR overlay

def _build_pr_scenario(db, make_repo, write_tree):
    """MAIN = sample tree. PR modifies pricing.py, adds extra.py, deletes checkout.py."""
    repo = make_repo()
    main = make_main(db, repo)
    main_root = write_tree(SAMPLE_TREE)
    scan(db, repo, main.snapshot_id, main_root)
    pr = make_pr_layer(db, repo, main)

    pr_root = write_tree({
        "pricing.py": """
            def apply_discount_v2(price, pct):
                return price * (1 - pct / 100)
        """,
        "extra.py": """
            def helper():
                return 1
        """,
    })
    scan(db, repo, pr.snapshot_id, pr_root, detect_deletions=False)
    db.execute(update(File).where(File.snapshot_id == pr.snapshot_id,
                                  File.file_path == "pricing.py").values(change_type="MODIFIED"))
    db.execute(update(File).where(File.snapshot_id == pr.snapshot_id,
                                  File.file_path == "extra.py").values(change_type="ADDED"))
    db.execute(text("""INSERT INTO files (repo_id, snapshot_id, file_path, file_name, change_type)
                       VALUES (:r, :s, 'checkout.py', 'checkout.py', 'DELETED')"""),
               {"r": repo, "s": pr.snapshot_id})
    db.flush()
    return repo, main, pr


def test_same_file_path_and_symbol_can_exist_in_main_and_pr_layer(db, make_repo, write_tree):
    repo, main, pr = _build_pr_scenario(db, make_repo, write_tree)
    assert file_id(db, main.snapshot_id, "pricing.py") != file_id(db, pr.snapshot_id, "pricing.py")
    # `Cart` exists in MAIN's pricing.py only; the PR version dropped it.
    assert symbol_id(db, main.snapshot_id, "Cart") is not None
    assert symbol_id(db, pr.snapshot_id, "Cart") is None


def test_effective_files_overlays_main(db, make_repo, write_tree):
    repo, main, pr = _build_pr_scenario(db, make_repo, write_tree)

    assert set(effective_paths(db, main.snapshot_id)) == {
        "pricing.py", "checkout.py", "tests/test_pricing.py"}

    eff = effective_paths(db, pr.snapshot_id)
    assert set(eff) == {"pricing.py", "extra.py", "tests/test_pricing.py"}   # checkout.py hidden
    assert eff["pricing.py"] == pr.snapshot_id                               # PR version wins
    assert eff["tests/test_pricing.py"] == main.snapshot_id                  # untouched -> MAIN


def test_effective_symbols_follow_effective_files(db, make_repo, write_tree):
    repo, main, pr = _build_pr_scenario(db, make_repo, write_tree)
    names = {r[0] for r in db.execute(
        text("SELECT qualified_name FROM effective_symbols(:s)"), {"s": pr.snapshot_id})}
    assert "apply_discount_v2" in names and "helper" in names
    assert "apply_discount" not in names        # replaced by the PR's pricing.py
    assert "checkout" not in names              # file deleted by the PR
    assert "test_discount" in names             # untouched file, read from MAIN


def test_broken_call_references_flags_removed_symbol(db, make_repo, write_tree):
    repo, main, pr = _build_pr_scenario(db, make_repo, write_tree)

    # Pretend the resolver linked the test's call to MAIN's apply_discount().
    target = symbol_id(db, main.snapshot_id, "apply_discount")
    test_file = file_id(db, main.snapshot_id, "tests/test_pricing.py")
    db.execute(update(FunctionCall).where(
        FunctionCall.repo_id == repo, FunctionCall.source_file_id == test_file,
        FunctionCall.called_name == "apply_discount",
    ).values(target_symbol_id=target, resolution="EXACT", evidence={"v": 1, "method": "test"}))
    db.flush()

    broken = db.execute(text("SELECT called_name, missing_file_path, missing_qualified_name "
                             "FROM broken_call_references(:s)"), {"s": pr.snapshot_id}).all()
    assert ("apply_discount", "pricing.py", "apply_discount") in [tuple(r) for r in broken]

    # In MAIN itself nothing is broken.
    assert db.execute(text("SELECT count(*) FROM broken_call_references(:s)"),
                      {"s": main.snapshot_id}).scalar() == 0


def test_discarding_pr_layer_leaves_main_untouched(db, make_repo, write_tree):
    repo, main, pr = _build_pr_scenario(db, make_repo, write_tree)
    before = {m.__tablename__: count(db, m, repo_id=repo)
              for m in ALL_CONTENT_TABLES if m is not File}
    main_files = count(db, File, snapshot_id=main.snapshot_id)
    main_symbols = set(db.scalars(
        select(Symbol.symbol_id).join(File, (File.repo_id == Symbol.repo_id) &
                                      (File.file_id == Symbol.file_id))
        .where(File.snapshot_id == main.snapshot_id)))

    db.execute(delete(Snapshot).where(Snapshot.snapshot_id == pr.snapshot_id))
    db.flush()

    assert count(db, File, snapshot_id=pr.snapshot_id) == 0
    assert count(db, File, snapshot_id=main.snapshot_id) == main_files
    assert main_symbols == set(db.scalars(
        select(Symbol.symbol_id).join(File, (File.repo_id == Symbol.repo_id) &
                                      (File.file_id == Symbol.file_id))
        .where(File.snapshot_id == main.snapshot_id)))
    assert count(db, Symbol, repo_id=repo) <= before["symbols"]


def test_symbol_edges_and_file_dependencies_views(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    scan(db, repo, main.snapshot_id, write_tree(SAMPLE_TREE))

    target = symbol_id(db, main.snapshot_id, "apply_discount")
    call = db.scalar(select(FunctionCall).where(
        FunctionCall.repo_id == repo, FunctionCall.called_name == "apply_discount",
        FunctionCall.source_symbol_id.is_not(None)))
    call.target_symbol_id, call.resolution, call.evidence = target, "EXACT", {"v": 1, "method": "test"}
    imp = db.scalar(select(Import).where(
        Import.repo_id == repo, Import.file_id == file_id(db, main.snapshot_id, "checkout.py")))
    imp.target_file_id, imp.resolution, imp.evidence = (
        file_id(db, main.snapshot_id, "pricing.py"), "EXACT", {"v": 1, "method": "test"})
    db.flush()

    callers = db.execute(text("SELECT src_symbol_id FROM symbol_edges "
                              "WHERE repo_id=:r AND dst_symbol_id=:t AND kind='CALLS'"),
                         {"r": repo, "t": target}).all()
    assert len(callers) == 1
    deps = db.execute(text("SELECT dst_file_id FROM file_dependencies WHERE repo_id=:r"),
                      {"r": repo}).all()
    assert len(deps) == 1


# ------------------------------------------------------------------ search

def test_trigram_and_fulltext_search(db, make_repo, write_tree):
    repo = make_repo()
    main = make_main(db, repo)
    scan(db, repo, main.snapshot_id, write_tree(SAMPLE_TREE))

    fuzzy = db.execute(text("SELECT symbol_name FROM symbols WHERE repo_id=:r "
                            "AND symbol_name % 'apply_discont'"), {"r": repo}).all()
    assert "apply_discount" in [r[0] for r in fuzzy]

    fts = db.execute(text("SELECT symbol_name FROM symbols WHERE repo_id=:r "
                          "AND search_vector @@ plainto_tsquery('simple', 'checkout')"),
                     {"r": repo}).all()
    assert "checkout" in [r[0] for r in fts]


# ------------------------------------------------------------------ scan lifecycle

@pytest.fixture()
def git_tree(write_tree):
    def _make(files):
        root = write_tree(files)
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"]):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
        return root
    return _make


def test_scan_lifecycle_success_then_failed_rescan_keeps_previous_state(
        db, make_repo, git_tree, monkeypatch):
    from app.services import parse_stage

    repo = make_repo()
    root = git_tree(SAMPLE_TREE)
    sha, branch = parse_stage._git_head(root)

    main = parse_stage.ensure_main_snapshot(db, repo, sha, branch)
    db.commit()
    assert main.status == "BUILDING"

    stats = parse_stage.run_parse_stage(db, repo_id=repo, snapshot_id=main.snapshot_id,
                                        workspace_path=root, commit_sha=sha, branch_name=branch)
    assert stats.added == 3
    db.refresh(main)
    assert main.status == "READY" and main.commit_sha == sha and main.ready_at

    first = db.scalar(select(Scan).where(Scan.snapshot_id == main.snapshot_id))
    assert (first.status, first.scan_type, first.files_added) == ("COMPLETED", "FULL", 3)

    symbols_before = count(db, Symbol, repo_id=repo)

    def boom(*a, **k):
        raise RuntimeError("simulated crash")
    monkeypatch.setattr(parse_stage, "persist_parse_result", boom)
    with pytest.raises(RuntimeError):
        parse_stage.run_parse_stage(db, repo_id=repo, snapshot_id=main.snapshot_id,
                                    workspace_path=root, commit_sha="f" * 40)

    db.refresh(main)
    assert main.status == "READY" and main.commit_sha == sha        # unchanged
    assert count(db, Symbol, repo_id=repo) == symbols_before
    failed = db.scalar(select(Scan).where(Scan.snapshot_id == main.snapshot_id,
                                          Scan.status == "FAILED"))
    assert failed.scan_type == "INCREMENTAL" and "simulated crash" in failed.error_message
    assert failed.from_commit_sha == sha


def test_first_scan_failure_marks_snapshot_failed(db, make_repo, git_tree, monkeypatch):
    from app.services import parse_stage

    repo = make_repo()
    root = git_tree(SAMPLE_TREE)
    sha, branch = parse_stage._git_head(root)
    main = parse_stage.ensure_main_snapshot(db, repo, sha, branch)
    db.commit()

    monkeypatch.setattr(parse_stage, "persist_parse_result",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("nope")))
    with pytest.raises(RuntimeError):
        parse_stage.run_parse_stage(db, repo_id=repo, snapshot_id=main.snapshot_id,
                                    workspace_path=root, commit_sha=sha)
    db.refresh(main)
    assert main.status == "FAILED"


def test_concurrent_scan_is_rejected_and_stale_scan_is_reclaimed(db, make_repo, git_tree):
    from app.services import parse_stage

    repo = make_repo()
    root = git_tree(SAMPLE_TREE)
    sha, branch = parse_stage._git_head(root)
    main = parse_stage.ensure_main_snapshot(db, repo, sha, branch)
    db.add(Scan(repo_id=repo, snapshot_id=main.snapshot_id, scan_type="FULL",
                status="RUNNING", to_commit_sha=sha))
    db.commit()

    with pytest.raises(parse_stage.ScanAlreadyRunning):
        parse_stage.run_parse_stage(db, repo_id=repo, snapshot_id=main.snapshot_id,
                                    workspace_path=root, commit_sha=sha)

    # A scan abandoned by a crashed worker (older than the stale limit) is reclaimed.
    db.execute(update(Scan).where(Scan.snapshot_id == main.snapshot_id)
               .values(started_at=func.now() - text("interval '2 hours'")))
    db.commit()
    stats = parse_stage.run_parse_stage(db, repo_id=repo, snapshot_id=main.snapshot_id,
                                        workspace_path=root, commit_sha=sha)
    assert stats.added == 3
    statuses = sorted(db.scalars(select(Scan.status).where(Scan.snapshot_id == main.snapshot_id)))
    assert statuses == ["COMPLETED", "FAILED"]
