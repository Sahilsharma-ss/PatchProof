"""R2 on a real PostgreSQL: loading a layer, resolving imports, storing evidence, idempotence, isolation."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select, text

from app.resolution.loader import load_layer
from app.resolution.python.resolver import RESOLVER_VERSION, PythonResolver
from app.resolution.service import resolve_snapshot
from app.resolution.sink import write_import_results
from database.models import File, FunctionCall, Import, ReferenceCandidate, Scan, Symbol

from .conftest import SAMPLE_TREE
from .test_schema_v2 import count, make_main, make_pr_layer, scan

TREE = {
    **SAMPLE_TREE,
    "src/utils.py": "def u():\n    return 1\n",
    "lib/utils.py": "def u():\n    return 2\n",
    "scripts/go.py": "import utils\nimport os\nfrom collections import OrderedDict\n",
    "broken.py": "def thing():\n    return 1\n\nx = = 5\n",
    "dead.py": "<<<<<<< HEAD\ndef gone():\n=======\n>>>>>>> b\n",
    "user.py": "from broken import thing\nfrom dead import gone\n",
}


def indexed(db, make_repo, write_tree, tree=None):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(tree or TREE)
    scan(db, repo, main.snapshot_id, root)
    return repo, main, root


def import_row(db, repo, path, module, name=None):
    return db.scalar(select(Import).join(File, (File.repo_id == Import.repo_id) & (File.file_id == Import.file_id))
                     .where(Import.repo_id == repo, File.file_path == path, Import.module_name == module,
                            Import.imported_name.is_(name) if name is None else Import.imported_name == name))


def py(stats):
    """The Python resolver's part of a ResolutionStats."""
    return stats.resolvers["python"]


def reload(db, model, pk):
    db.expire_all()
    return db.get(model, pk)


# ------------------------------------------------------------------ loading

def test_load_layer_matches_the_stored_rows(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    view = load_layer(db, repo, main.snapshot_id, "python")
    assert len(view.files) == count(db, File, repo_id=repo)
    assert len(view.symbols) == count(db, Symbol, repo_id=repo)
    assert len(view.imports) == count(db, Import, repo_id=repo)
    assert {f.parse_status for f in view.files.values()} == {"PARSED", "PARTIAL", "FAILED"}
    assert view.repo_id == repo and view.snapshot_id == main.snapshot_id


def test_load_layer_refuses_foreign_snapshots_and_reads_a_pr_layer_through_effective_files(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree, SAMPLE_TREE)
    other, other_main, _ = indexed(db, make_repo, write_tree, SAMPLE_TREE)
    with pytest.raises(ValueError):
        load_layer(db, repo, other_main.snapshot_id, "python")                       # another repository's snapshot
    pr = make_pr_layer(db, repo, main)
    view = load_layer(db, repo, pr.snapshot_id, "python")        # S6: an empty PR layer shows MAIN's files unchanged
    main_view = load_layer(db, repo, main.snapshot_id, "python")
    assert {f.path for f in view.files.values()} == {f.path for f in main_view.files.values()} != set()


# ------------------------------------------------------------------ resolving and storing

def test_resolve_snapshot_stores_results_with_evidence(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    stats = py(resolve_snapshot(db, repo, main.snapshot_id))
    db.flush()

    row = import_row(db, repo, "checkout.py", "pricing", "apply_discount")
    assert (row.resolution, row.resolution_method, row.resolver_version) == ("EXACT", "from_member", RESOLVER_VERSION)
    assert row.target_symbol_id == db.scalar(select(Symbol.symbol_id).where(
        Symbol.repo_id == repo, Symbol.qualified_name == "apply_discount"))
    assert row.target_file_id == db.scalar(select(File.file_id).where(File.repo_id == repo, File.file_path == "pricing.py"))
    assert row.resolved_at is not None and row.evidence["steps"] and row.evidence["target_key"]["path"] == "pricing.py"

    assert import_row(db, repo, "scripts/go.py", "os").resolution == "EXTERNAL"
    ext = import_row(db, repo, "scripts/go.py", "collections", "OrderedDict")
    assert ext.resolution == "EXTERNAL" and ext.evidence["external"]["qualname"] == "collections.OrderedDict"
    assert import_row(db, repo, "user.py", "broken", "thing").resolution == "INFERRED"
    gone = import_row(db, repo, "user.py", "dead", "gone")
    assert (gone.resolution, gone.reason_code, gone.target_file_id) == ("UNRESOLVED", "module_failed", None)

    # no import is left PENDING and no evidence is a JSON null; calls are resolved too (R3)
    assert count(db, Import, repo_id=repo, resolution="PENDING") == 0
    assert db.scalar(text("SELECT count(*) FROM imports WHERE repo_id = :r AND jsonb_typeof(evidence) <> 'object'"),
                     {"r": repo}) == 0
    assert count(db, FunctionCall, repo_id=repo, resolution="PENDING") == 0
    assert sum(stats.imports.values()) == count(db, Import, repo_id=repo)
    assert stats.files_incomplete == 2 and stats.imports_write.changed == count(db, Import, repo_id=repo)


def test_ambiguous_imports_store_their_candidates(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    amb = import_row(db, repo, "scripts/go.py", "utils")
    assert (amb.resolution, amb.reason_code, amb.candidate_count, amb.target_file_id) == ("AMBIGUOUS", "multiple_roots", 2, None)
    paths = sorted(p for (p,) in db.execute(
        select(File.file_path).join(ReferenceCandidate, (ReferenceCandidate.repo_id == File.repo_id)
                                    & (ReferenceCandidate.candidate_file_id == File.file_id))
        .where(ReferenceCandidate.import_id == amb.import_id)))
    assert paths == ["lib/utils.py", "src/utils.py"]


def test_second_run_changes_nothing_and_keeps_resolved_at(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    before = sorted(db.execute(select(Import.import_id, Import.resolved_at, Import.resolution, Import.evidence)).all(),
                    key=lambda r: str(r[0]))
    cands = count(db, ReferenceCandidate, repo_id=repo)

    stats = py(resolve_snapshot(db, repo, main.snapshot_id))
    db.flush()

    assert stats.imports_write.changed == 0 and stats.imports_write.unchanged == count(db, Import, repo_id=repo)
    after = sorted(db.execute(select(Import.import_id, Import.resolved_at, Import.resolution, Import.evidence)).all(),
                   key=lambda r: str(r[0]))
    assert before == after and count(db, ReferenceCandidate, repo_id=repo) == cands


def test_changes_to_facts_change_the_results_and_nothing_else(db, make_repo, write_tree):
    repo, main, root = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    go_utils = import_row(db, repo, "scripts/go.py", "utils").import_id
    checkout = import_row(db, repo, "checkout.py", "pricing", "apply_discount").import_id
    os_row = import_row(db, repo, "scripts/go.py", "os")
    os_stamp = os_row.resolved_at

    # 1. pricing.py loses the function: the persistence layer resets the inbound link; the resolver then says why
    (root / "pricing.py").write_text("def other():\n    return 1\n")
    scan(db, repo, main.snapshot_id, root)
    assert reload(db, Import, checkout).resolution == "PENDING"
    stats = py(resolve_snapshot(db, repo, main.snapshot_id))
    db.flush()
    row = reload(db, Import, checkout)
    assert (row.resolution, row.reason_code, row.target_symbol_id) == ("UNRESOLVED", "member_not_found", None)
    assert stats.imports_write.changed == 2             # the checkout and the test import; nothing else was rewritten
    assert reload(db, Import, os_row.import_id).resolved_at == os_stamp

    # 2. one of the competing roots disappears: the ambiguity resolves and its candidate rows go
    (root / "lib" / "utils.py").unlink()
    scan(db, repo, main.snapshot_id, root)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    row = reload(db, Import, go_utils)
    assert (row.resolution, row.target_file_id is not None) == ("EXACT", True)
    assert count(db, ReferenceCandidate, repo_id=repo) == 0

    # 3. it comes back: ambiguous again
    (root / "lib").mkdir(exist_ok=True)
    (root / "lib" / "utils.py").write_text("def u():\n    return 3\n")
    scan(db, repo, main.snapshot_id, root)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    assert reload(db, Import, go_utils).resolution == "AMBIGUOUS" and count(db, ReferenceCandidate, repo_id=repo) == 2


def test_a_new_module_resolves_a_previously_unresolved_import_on_rerun(db, make_repo, write_tree):
    """Why design doc 08 section 9 needs negative-lookup invalidation: the importing file never changed."""
    repo, main, root = indexed(db, make_repo, write_tree, {"app.py": "import pkg.helper\n", "pkg/__init__.py": ""})
    resolve_snapshot(db, repo, main.snapshot_id)
    row = import_row(db, repo, "app.py", "pkg.helper")
    assert (row.resolution, row.reason_code) == ("UNRESOLVED", "module_not_found")
    (root / "pkg" / "helper.py").write_text("X = 1\n")
    scan(db, repo, main.snapshot_id, root)                        # app.py is unchanged: its row is NOT reset by persistence
    assert reload(db, Import, row.import_id).resolution == "UNRESOLVED"
    resolve_snapshot(db, repo, main.snapshot_id)                  # a whole-snapshot run corrects it
    db.flush()
    assert reload(db, Import, row.import_id).resolution == "EXACT"


def test_scan_row_receives_the_coverage_stats(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    s = Scan(repo_id=repo, snapshot_id=main.snapshot_id, scan_type="FULL", status="COMPLETED", to_commit_sha="a" * 40)
    db.add(s)
    db.flush()
    stats = py(resolve_snapshot(db, repo, main.snapshot_id, scan_id=s.scan_id))
    db.flush()
    stored = reload(db, Scan, s.scan_id).resolution_stats["resolvers"]["python"]
    assert stored["languages"] == ["python"] and stored["resolver_version"] == RESOLVER_VERSION
    assert sum(stored["imports"].values()) == sum(stats.imports.values()) and stored["files_incomplete"] == 2
    assert stored["import_reasons"]["module_failed"] == 1


# ------------------------------------------------------------------ isolation and safety

def test_identical_repositories_never_link_into_each_other(db, make_repo, write_tree):
    a, a_main, _ = indexed(db, make_repo, write_tree)
    b, b_main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, a, a_main.snapshot_id)
    resolve_snapshot(db, b, b_main.snapshot_id)
    db.flush()
    for repo in (a, b):
        crossing = db.scalar(text("""
            SELECT count(*) FROM imports i
            LEFT JOIN files f ON f.file_id = i.target_file_id
            LEFT JOIN symbols s ON s.symbol_id = i.target_symbol_id
            WHERE i.repo_id = :r AND ((f.file_id IS NOT NULL AND f.repo_id <> :r) OR (s.symbol_id IS NOT NULL AND s.repo_id <> :r))
        """), {"r": repo})
        assert crossing == 0
    a_rows = {(p, m, n): (r, t) for p, m, n, r, t in db.execute(text("""
        SELECT f.file_path, i.module_name, i.imported_name, i.resolution, (i.target_file_id IS NOT NULL) FROM imports i
        JOIN files f ON f.file_id = i.file_id WHERE i.repo_id = :r"""), {"r": a})}
    b_rows = {(p, m, n): (r, t) for p, m, n, r, t in db.execute(text("""
        SELECT f.file_path, i.module_name, i.imported_name, i.resolution, (i.target_file_id IS NOT NULL) FROM imports i
        JOIN files f ON f.file_id = i.file_id WHERE i.repo_id = :r"""), {"r": b})}
    assert a_rows == b_rows and a_rows


def test_the_sink_refuses_results_for_imports_outside_the_layer(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    other, other_main, _ = indexed(db, make_repo, write_tree)
    view = load_layer(db, repo, main.snapshot_id, "python")
    foreign_view = load_layer(db, other, other_main.snapshot_id, "python")
    results = PythonResolver(foreign_view).resolve_imports()
    with pytest.raises(ValueError):
        write_import_results(db, repo, view.imports.keys(), results, version=RESOLVER_VERSION)
    assert count(db, Import, repo_id=repo, resolution="PENDING") == count(db, Import, repo_id=repo)


def test_a_language_without_a_resolver_leaves_its_references_pending(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree, SAMPLE_TREE)
    stats = resolve_snapshot(db, repo, main.snapshot_id, languages=["cobol"])
    assert stats.resolvers == {}
    assert count(db, Import, repo_id=repo, resolution="PENDING") == count(db, Import, repo_id=repo)
