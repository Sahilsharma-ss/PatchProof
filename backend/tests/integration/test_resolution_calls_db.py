"""R3 on a real PostgreSQL: Python calls loaded from the database, resolved, stored with evidence and candidates."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select, text

from app.resolution.loader import load_layer
from app.resolution.python.resolver import RESOLVER_VERSION, PythonResolver
from app.resolution.service import resolve_snapshot
from app.resolution.sink import write_call_results
from app.resolution.types import Resolution
from database.models import File, FunctionCall, ReferenceCandidate, Scan, Symbol
from tests.benchmarks.resolution.harness.languages import PYTHON
from tests.benchmarks.resolution.harness.raw import load_facts

from .conftest import SAMPLE_TREE
from .test_schema_v2 import count, make_main, scan

TREE = {
    **SAMPLE_TREE,
    "src/utils.py": "def u():\n    return 1\n",
    "lib/utils.py": "def u():\n    return 2\n",
    "scripts/go.py": "import utils\nimport os\n\ndef run(cb):\n    utils.u()\n    os.getcwd()\n    len([])\n    cb()\n    nope()\n",
    "broken.py": "def thing():\n    return 1\n\nx = = 5\n\ndef user():\n    return thing()\n",
}


def indexed(db, make_repo, write_tree, tree=None):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(tree or TREE)
    scan(db, repo, main.snapshot_id, root)
    return repo, main, root


def py(stats):
    return stats.resolvers["python"]


def call_row(db, repo, path, name, nth=0):
    rows = db.scalars(select(FunctionCall).join(File, (File.repo_id == FunctionCall.repo_id)
                                                & (File.file_id == FunctionCall.source_file_id))
                      .where(FunctionCall.repo_id == repo, File.file_path == path, FunctionCall.called_name == name)
                      .order_by(FunctionCall.line_number, FunctionCall.call_id)).all()
    return rows[nth]


def reload(db, model, pk):
    db.expire_all()
    return db.get(model, pk)


def test_calls_are_stored_with_status_method_evidence_and_target(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    stats = py(resolve_snapshot(db, repo, main.snapshot_id))
    db.flush()

    apply = call_row(db, repo, "checkout.py", "apply_discount")
    assert (apply.resolution, apply.resolution_method, apply.resolver_version) == ("EXACT", "import_from", RESOLVER_VERSION)
    assert apply.target_symbol_id == db.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo,
                                                                              Symbol.qualified_name == "apply_discount"))
    assert apply.evidence["steps"][0]["k"] == "call" and apply.evidence["target_key"]["path"] == "pricing.py"
    assert apply.resolved_at is not None

    getcwd = call_row(db, repo, "scripts/go.py", "getcwd")
    assert (getcwd.resolution, getcwd.resolution_method, getcwd.evidence["external"]["qualname"]) == ("EXTERNAL", "stdlib", "os.getcwd")
    assert call_row(db, repo, "scripts/go.py", "len").resolution_method == "builtin"
    cb = call_row(db, repo, "scripts/go.py", "cb")
    assert (cb.resolution, cb.reason_code, cb.target_symbol_id) == ("UNRESOLVED", "callable_value", None)
    assert call_row(db, repo, "scripts/go.py", "nope").reason_code == "name_not_found"
    partial = call_row(db, repo, "broken.py", "thing")
    assert (partial.resolution, "partial_file" in partial.evidence["caveats"]) == ("INFERRED", True)

    assert count(db, FunctionCall, repo_id=repo, resolution="PENDING") == 0
    assert db.scalar(text("SELECT count(*) FROM function_calls WHERE repo_id = :r AND jsonb_typeof(evidence) <> 'object'"),
                     {"r": repo}) == 0
    assert sum(stats.calls.values()) == count(db, FunctionCall, repo_id=repo) and stats.calls_write.changed == sum(stats.calls.values())


def test_ambiguous_calls_store_symbol_candidates(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    amb = call_row(db, repo, "scripts/go.py", "u")
    assert (amb.resolution, amb.reason_code, amb.candidate_count, amb.target_symbol_id) == ("AMBIGUOUS", "multiple_roots", 2, None)
    paths = sorted(p for (p,) in db.execute(
        select(File.file_path).join(Symbol, (Symbol.repo_id == File.repo_id) & (Symbol.file_id == File.file_id))
        .join(ReferenceCandidate, (ReferenceCandidate.repo_id == Symbol.repo_id) & (ReferenceCandidate.candidate_symbol_id == Symbol.symbol_id))
        .where(ReferenceCandidate.call_id == amb.call_id)))
    assert paths == ["lib/utils.py", "src/utils.py"]


def test_the_database_loader_and_the_in_memory_loader_resolve_identically(db, make_repo, write_tree):
    """Guards loader.py (columns, joins, parameters, extra) against the benchmark's own row building."""
    repo, main, root = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    stored = {}
    for c, path, qname in db.execute(
            select(FunctionCall, File.file_path, Symbol.qualified_name)
            .join(File, (File.repo_id == FunctionCall.repo_id) & (File.file_id == FunctionCall.source_file_id))
            .outerjoin(Symbol, (Symbol.repo_id == FunctionCall.repo_id) & (Symbol.symbol_id == FunctionCall.source_symbol_id))
            .where(FunctionCall.repo_id == repo)):
        target = db.get(Symbol, c.target_symbol_id).qualified_name if c.target_symbol_id else None
        stored.setdefault((path, c.line_number, c.extra["callee_expr"]), []).append((c.resolution, c.reason_code, target))

    facts = load_facts(root, PYTHON)
    mem = PythonResolver(facts.view).resolve_calls()
    expected = {}
    for sid, cid in facts.call_ids.items():
        r = mem[cid]
        target = facts.view.symbols[r.target_symbol_id].qualified_name if r.target_symbol_id else None
        expected.setdefault((sid[0], sid[1], sid[3]), []).append((r.status, r.reason, target))
    assert {k: sorted(v, key=str) for k, v in stored.items()} == {k: sorted(v, key=str) for k, v in expected.items()}


def test_second_run_changes_nothing(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    before = sorted(db.execute(select(FunctionCall.call_id, FunctionCall.resolved_at, FunctionCall.evidence)).all(), key=lambda r: str(r[0]))
    stats = py(resolve_snapshot(db, repo, main.snapshot_id))
    db.flush()
    assert stats.calls_write.changed == 0 and stats.imports_write.changed == 0
    assert before == sorted(db.execute(select(FunctionCall.call_id, FunctionCall.resolved_at, FunctionCall.evidence)).all(),
                            key=lambda r: str(r[0]))


def test_a_changed_target_resets_the_link_and_the_resolver_restores_it(db, make_repo, write_tree):
    repo, main, root = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    cid = call_row(db, repo, "checkout.py", "apply_discount").call_id

    (root / "pricing.py").write_text("def other():\n    return 1\n")
    scan(db, repo, main.snapshot_id, root)
    row = reload(db, FunctionCall, cid)
    assert (row.resolution, row.evidence, row.target_symbol_id, row.resolver_version) == ("PENDING", None, None, None)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    row = reload(db, FunctionCall, cid)
    assert (row.resolution, row.reason_code) == ("UNRESOLVED", "import_unresolved")          # the import lost its target

    (root / "pricing.py").write_text("def apply_discount(price, pct):\n    return price\n")
    scan(db, repo, main.snapshot_id, root)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    assert reload(db, FunctionCall, cid).resolution == "EXACT"


def test_resolving_again_corrects_calls_whose_own_file_never_changed(db, make_repo, write_tree):
    """The caller file is untouched, so persistence resets nothing; a whole-snapshot run still gets it right."""
    repo, main, root = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    cid = call_row(db, repo, "scripts/go.py", "u").call_id
    assert reload(db, FunctionCall, cid).resolution == "AMBIGUOUS" and count(db, ReferenceCandidate, call_id=cid) == 2

    (root / "lib" / "utils.py").unlink()
    scan(db, repo, main.snapshot_id, root)
    assert reload(db, FunctionCall, cid).resolution == "AMBIGUOUS"                 # stale until the resolver runs (R6 fixes this)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    row = reload(db, FunctionCall, cid)
    assert (row.resolution, row.target_symbol_id is not None) == ("EXACT", True)
    assert count(db, ReferenceCandidate, repo_id=repo) == 0                        # the import's and the call's candidates


def test_identical_repositories_never_link_calls_into_each_other(db, make_repo, write_tree):
    a, a_main, _ = indexed(db, make_repo, write_tree)
    b, b_main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, a, a_main.snapshot_id)
    resolve_snapshot(db, b, b_main.snapshot_id)
    db.flush()
    crossing = db.scalar(text("""SELECT count(*) FROM function_calls c JOIN symbols s ON s.symbol_id = c.target_symbol_id
                                 WHERE s.repo_id <> c.repo_id"""))
    assert crossing == 0
    shape = lambda repo: sorted(db.execute(text("""
        SELECT f.file_path, c.line_number, c.called_name, c.resolution, c.reason_code FROM function_calls c
        JOIN files f ON f.file_id = c.source_file_id WHERE c.repo_id = :r"""), {"r": repo}).all())
    assert shape(a) == shape(b) and shape(a)


def test_the_sink_refuses_a_call_result_that_links_to_a_file(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree, SAMPLE_TREE)
    view = load_layer(db, repo, main.snapshot_id, "python", with_calls=True)
    some_call = next(iter(view.calls))
    some_file = next(iter(view.files))
    bad = Resolution("EXACT", "m", {"v": 1, "method": "m"}, target_file_id=some_file)
    with pytest.raises(ValueError):
        write_call_results(db, repo, view.calls.keys(), {some_call: bad}, version=1)


def test_scan_stats_include_the_call_coverage(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    s = Scan(repo_id=repo, snapshot_id=main.snapshot_id, scan_type="FULL", status="COMPLETED", to_commit_sha="a" * 40)
    db.add(s)
    db.flush()
    stats = py(resolve_snapshot(db, repo, main.snapshot_id, scan_id=s.scan_id))
    db.flush()
    stored = reload(db, Scan, s.scan_id).resolution_stats["resolvers"]["python"]
    assert sum(stored["calls"].values()) == sum(stats.calls.values()) > 0
    assert stored["call_reasons"]["callable_value"] == 1 and stored["rows_written"]["calls"] == stats.calls_write.changed
