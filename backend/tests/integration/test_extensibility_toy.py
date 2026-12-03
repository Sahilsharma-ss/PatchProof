"""
Extensibility proof, part 2: a language that exists only in tests goes through the REAL shared persistence,
orchestration, sink, candidates and retrieval with no change to any of them, side by side with Python in the same
repository snapshot. See tests/benchmarks/resolution/test_extensibility.py for parts 1 and 3.
"""
from __future__ import annotations

import textwrap

import pytest
from sqlalchemy import func, select

from app.resolution import registry
from app.resolution.service import resolve_snapshot
from app.retrieval import RetrievalService, authorize_repository, read_transaction
from app.services.parser.parser_manager import ParseResult, ParserManager
from app.services.repository_persistence import persist_parse_result
from database.models import File, FunctionCall, Import, ReferenceCandidate
from tests.integration.retrieval.helpers import add_main_snapshot, add_repo, add_user, delete_users, link
from tests.support.toy_language import parse_toy_tree

from .test_schema_v2 import count

TREE = {
    "a.toy": "import b\nimport json\ndef main\ncall helper\ncall b.util\ncall missing\ncall json.dumps\ndef helper\n",
    "b.toy": "def util\ndef dup\ndef dup\n",
    "c.toy": "import b\ncall dup\n",
    "d.toy": "import b\nimport e\ncall util\n",
    "e.toy": "def util\n",
    "app.py": "import os\nfrom helpers import util\n\ndef go():\n    return util()\n",
    "helpers.py": "def util():\n    return 1\n",
}


@pytest.fixture()
def toy_registered(monkeypatch):
    monkeypatch.setitem(registry.RESOLVER_CLASSES, "toy", "tests.support.toy_language:ToyResolver")


def parse_mixed(root) -> ParseResult:
    """Python by the repository's real extractor, 'toy' by the test extractor: one ParseResult, as in a real scan."""
    py = ParserManager(repo_root=root).parse_repository()
    return ParseResult(repository_path=str(root), files=[*py.files, *parse_toy_tree(root)])


@pytest.fixture()
def indexed(db, engine, toy_registered, write_tree):
    user = add_user(db, "toyuser")
    repo = add_repo(db, "mixed")
    link(db, user, repo, "OWNER")
    main = add_main_snapshot(db, repo)
    root = write_tree(TREE)
    stats = persist_parse_result(db, repo.repo_id, main.snapshot_id, parse_mixed(root), root)
    db.flush()
    assert stats.added == len(TREE) and not stats.failed
    yield type("I", (), dict(user=user, repo=repo, main=main, root=root))
    db.rollback()
    from sqlalchemy.orm import Session
    cleanup = Session(engine)
    delete_users(cleanup, [user])
    cleanup.close()


def rows(db, repo, path):
    return db.execute(select(FunctionCall.called_name, FunctionCall.resolution, FunctionCall.reason_code,
                             FunctionCall.target_symbol_id, FunctionCall.candidate_count)
                      .join(File, (File.repo_id == FunctionCall.repo_id) & (File.file_id == FunctionCall.source_file_id))
                      .where(FunctionCall.repo_id == repo.repo_id, File.file_path == path)).all()


def test_persistence_stores_the_new_language_without_changes(db, indexed):
    languages = dict(db.execute(select(File.language, func.count()).where(File.repo_id == indexed.repo.repo_id)
                                .group_by(File.language)).all())
    assert languages == {"toy": 5, "python": 2}
    assert {pv for (pv,) in db.execute(select(File.parser_version).where(File.language == "toy"))} == {1}   # default version


def test_orchestration_runs_every_registered_resolver_for_the_languages_present(db, indexed):
    stats = resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    db.flush()
    assert set(stats.resolvers) == {"python", "toy"}
    toy = stats.resolvers["toy"]
    assert toy.languages == ("toy",) and toy.files == 5 and sum(toy.calls.values()) == 6
    assert dict(toy.bases) == {} and toy.overrides == 0                 # the hierarchy hook is optional
    assert dict(toy.call_reasons) == {"name_not_found": 1, "toy_duplicate": 1, "multiple_providers": 1}   # its own reason code
    py = stats.resolvers["python"]
    assert sum(py.imports.values()) == 2 and dict(py.calls) == {"EXACT": 1}      # python resolves its own `util()` call


def test_toy_results_are_stored_with_evidence_and_candidates(db, indexed):
    resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    db.flush()
    by_name = {r.called_name: r for r in rows(db, indexed.repo, "a.toy")}
    assert by_name["helper"].resolution == "EXACT" and by_name["helper"].target_symbol_id is not None
    assert by_name["util"].resolution == "EXACT"                       # b.util
    assert by_name["missing"].resolution == "UNRESOLVED" and by_name["missing"].reason_code == "name_not_found"
    assert by_name["dumps"].resolution == "EXTERNAL"
    d = rows(db, indexed.repo, "d.toy")[0]
    assert (d.resolution, d.reason_code, d.candidate_count, d.target_symbol_id) == ("AMBIGUOUS", "multiple_providers", 2, None)
    assert count(db, ReferenceCandidate, repo_id=indexed.repo.repo_id) == 2
    assert db.scalar(select(func.count()).select_from(FunctionCall).where(
        FunctionCall.repo_id == indexed.repo.repo_id, FunctionCall.resolution != "PENDING",
        FunctionCall.evidence.is_(None))) == 0
    assert count(db, Import, repo_id=indexed.repo.repo_id, resolution="PENDING") == 0


def test_languages_do_not_leak_into_each_others_layers(db, indexed):
    from app.resolution.loader import load_layer
    toy_view = load_layer(db, indexed.repo.repo_id, indexed.main.snapshot_id, "toy", with_calls=True)
    py_view = load_layer(db, indexed.repo.repo_id, indexed.main.snapshot_id, "python")
    assert {f.path for f in toy_view.files.values()} == {"a.toy", "b.toy", "c.toy", "d.toy", "e.toy"}
    assert {f.path for f in py_view.files.values()} == {"app.py", "helpers.py"}
    assert len(toy_view.calls) == 6 and not py_view.calls


def test_rerunning_changes_nothing_for_any_language(db, indexed):
    resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    db.flush()
    again = resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    assert all(st.imports_write.changed == 0 and st.calls_write.changed == 0 for st in again.resolvers.values())


def test_a_change_to_a_toy_file_resets_and_reresolves_through_shared_persistence(db, indexed):
    resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    db.flush()
    (indexed.root / "e.toy").write_text("def other\n")                    # d.toy's ambiguity disappears
    persist_parse_result(db, indexed.repo.repo_id, indexed.main.snapshot_id, parse_mixed(indexed.root), indexed.root)
    resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    db.flush()
    d = rows(db, indexed.repo, "d.toy")[0]
    assert (d.resolution, d.target_symbol_id is not None) == ("EXACT", True)
    assert count(db, ReferenceCandidate, repo_id=indexed.repo.repo_id) == 0


def test_retrieval_reads_the_new_languages_resolution_unchanged(db, indexed):
    resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    db.commit()
    with read_transaction(db):
        svc = RetrievalService(db, authorize_repository(db, indexed.user, indexed.repo.github_repo_id))
        calls = {c.called_name: c for c in svc.list_file_calls("a.toy").data}
        imports = {i.module: i for i in svc.list_file_imports("a.toy").data}
    assert calls["helper"].resolved and calls["helper"].resolution == "EXACT" and calls["helper"].target_symbol_id
    assert calls["missing"].resolved is False and calls["missing"].resolution == "UNRESOLVED"
    assert calls["dumps"].resolved is False and calls["dumps"].resolution == "EXTERNAL"
    assert imports["b"].resolved and imports["json"].resolution == "EXTERNAL"


def test_the_resolved_relationship_endpoints_serve_the_new_language_unchanged(db, indexed):
    """R7 callers / callees / dependencies read stored results; a language that exists only in tests gets them for free."""
    resolve_snapshot(db, indexed.repo.repo_id, indexed.main.snapshot_id)
    db.commit()
    with read_transaction(db):
        svc = RetrievalService(db, authorize_repository(db, indexed.user, indexed.repo.github_repo_id))
        helper = [s for s in svc.list_file_symbols("a.toy").data.symbols if s.qualified_name == "helper"][0].symbol_id
        main = [s for s in svc.list_file_symbols("a.toy").data.symbols if s.qualified_name == "main"][0].symbol_id
        callers = svc.get_callers(helper).data
        callees = svc.get_callees(main).data
        deps = svc.get_file_dependencies("a.toy").data
        dependents = svc.get_file_dependents("b.toy").data
        coverage = svc.get_repository_summary().data.resolution
    assert [(c.caller.qualified_name, c.caller_file_path, c.resolution, c.method) for c in callers.callers] == [
        ("main", "a.toy", "EXACT", "toy_call")]
    assert sorted(t.symbol.qualified_name for t in callees.resolved) == ["helper", "util"]
    assert [(e.qualname, e.origin) for e in callees.external] == [("json.dumps", "third_party")] and callees.unresolved_by_reason == {"name_not_found": 1}
    assert [d.file_path for d in deps.dependencies] == ["b.toy"] and [e.module for e in deps.external] == ["json"]
    assert sorted(d.file_path for d in dependents.dependents) == ["a.toy", "c.toy", "d.toy"]
    assert coverage.calls.by_status["AMBIGUOUS"] == 1 and coverage.calls.reasons["toy_duplicate"] == 1   # its own reason code
