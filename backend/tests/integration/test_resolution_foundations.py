"""
Step 3 / R1 foundations on a real PostgreSQL: migration 0006 invariants and triggers, candidates, parser
versioning and the change lists the resolver planner will need (design doc 08, sections 8, 9, 12).
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from app.services import row_mapper
from app.services.parser import versions
from database.models import File, FunctionCall, Import, ReferenceCandidate, Repository, Symbol

from .conftest import SAMPLE_TREE
from .test_schema_v2 import count, file_id, make_main, scan, symbol_id

EV = {"v": 1, "method": "test", "steps": []}
LINK = dict(resolution="EXACT", resolution_method="import_from", evidence=EV, resolver_version=1)


def indexed(db, make_repo, write_tree, tree=None):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(tree or SAMPLE_TREE)
    stats = scan(db, repo, main.snapshot_id, root)
    return repo, main, root, stats


def checkout_call(db, repo):
    return db.scalar(select(FunctionCall).where(FunctionCall.repo_id == repo,
                                                FunctionCall.called_name == "apply_discount",
                                                FunctionCall.source_symbol_id.is_not(None)).limit(1))


def link_call(db, repo, main):
    """Point the call in checkout.py at pricing.apply_discount, as a resolver would."""
    call = db.scalar(select(FunctionCall).where(
        FunctionCall.repo_id == repo, FunctionCall.called_name == "apply_discount",
        FunctionCall.source_file_id == file_id(db, main.snapshot_id, "checkout.py")))
    target = symbol_id(db, main.snapshot_id, "apply_discount")
    db.execute(update(FunctionCall).where(FunctionCall.call_id == call.call_id).values(
        target_symbol_id=target, **LINK))
    db.flush()
    return call.call_id, target


def link_import(db, repo, main):
    imp = db.scalar(select(Import).where(Import.repo_id == repo, Import.module_name == "pricing",
                                         Import.file_id == file_id(db, main.snapshot_id, "checkout.py")))
    db.execute(update(Import).where(Import.import_id == imp.import_id).values(
        target_file_id=file_id(db, main.snapshot_id, "pricing.py"),
        target_symbol_id=symbol_id(db, main.snapshot_id, "apply_discount"), **LINK))
    db.flush()
    return imp.import_id


def reload_call(db, call_id):
    db.expire_all()
    return db.get(FunctionCall, call_id)


def reload_import(db, import_id):
    db.expire_all()
    return db.get(Import, import_id)


def assert_pending(row):
    assert row.resolution == "PENDING"
    assert (row.resolution_method, row.evidence, row.reason_code, row.resolver_version, row.resolved_at,
            row.candidate_count) == (None,) * 6
    assert getattr(row, "target_symbol_id") is None


# ------------------------------------------------------------------ new columns start empty

def test_scan_leaves_every_new_resolution_field_empty_and_stamps_parser_version(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    for row in db.scalars(select(FunctionCall).where(FunctionCall.repo_id == repo)):
        assert_pending(row)
    for row in db.scalars(select(Import).where(Import.repo_id == repo)):
        assert row.resolution == "PENDING" and row.evidence is None and row.target_file_id is None
    assert {v for (v,) in db.execute(select(File.parser_version).where(File.repo_id == repo))} == \
        {versions.parser_version("python")}


# ------------------------------------------------------------------ invariants

def test_check_constraints_reject_contradictions(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    call_id, target = link_call(db, repo, main)
    other = symbol_id(db, main.snapshot_id, "checkout")
    bad = [
        dict(resolution="EXTERNAL", target_symbol_id=target, evidence=EV),      # target on a non-link
        dict(resolution="EXACT", target_symbol_id=None, evidence=EV),           # link without target
        dict(resolution="EXACT", target_symbol_id=other, evidence=None),        # link without evidence
        dict(resolution="UNRESOLVED", target_symbol_id=None, evidence=None),    # verdict without evidence
        dict(resolution="PENDING", target_symbol_id=other, evidence=None),      # stale target
        dict(resolution="MAYBE", target_symbol_id=None, evidence=EV),           # outside the vocabulary
        dict(resolution="EXACT", target_symbol_id=other, evidence=text("'null'::jsonb")),   # JSON null is not evidence
        dict(resolution="UNRESOLVED", target_symbol_id=None, evidence=text("'[]'::jsonb")),  # evidence is an object
    ]
    accepted = []
    for values in bad:
        try:
            with db.begin_nested():
                db.execute(update(FunctionCall).where(FunctionCall.call_id == call_id).values(**values))
            accepted.append(values["resolution"] + "/" + str(values["target_symbol_id"] is not None))
        except IntegrityError:
            pass
    assert accepted == [], f"the database accepted: {accepted}"
    imp = db.scalar(select(Import.import_id).where(Import.repo_id == repo).limit(1))
    for values in [dict(resolution="EXACT", target_file_id=None, target_symbol_id=None, evidence=EV),
                   dict(resolution="EXTERNAL", target_file_id=file_id(db, main.snapshot_id, "pricing.py"),
                        evidence=EV),
                   dict(resolution="UNRESOLVED", evidence=None)]:
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.execute(update(Import).where(Import.import_id == imp).values(**values))


def test_legal_resolver_writes_are_untouched_by_the_trigger(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    call_id, _ = link_call(db, repo, main)
    new_target = symbol_id(db, main.snapshot_id, "checkout")
    # re-point to another target with fresh evidence: stays a link
    db.execute(update(FunctionCall).where(FunctionCall.call_id == call_id).values(
        target_symbol_id=new_target, evidence={"v": 1, "method": "other"}, resolved_at=text("now()")))
    db.flush()
    row = reload_call(db, call_id)
    assert row.resolution == "EXACT" and row.target_symbol_id == new_target
    # downgrade to unresolved: allowed, keeps its evidence and reason
    db.execute(update(FunctionCall).where(FunctionCall.call_id == call_id).values(
        target_symbol_id=None, resolution="UNRESOLVED", reason_code="dynamic_callee",
        evidence={"v": 1, "method": "none"}, resolved_at=text("now()")))
    db.flush()
    row = reload_call(db, call_id)
    assert row.resolution == "UNRESOLVED" and row.reason_code == "dynamic_callee" and row.evidence


# ------------------------------------------------------------------ foreign-key SET NULL keeps the invariant

def test_deleting_a_calls_target_symbol_returns_it_to_pending(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    call_id, target = link_call(db, repo, main)
    db.execute(delete(Symbol).where(Symbol.symbol_id == target))
    db.flush()
    assert_pending(reload_call(db, call_id))


def test_deleting_an_import_target_symbol_or_file_returns_it_to_pending(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    imp = link_import(db, repo, main)
    db.execute(delete(Symbol).where(Symbol.symbol_id == symbol_id(db, main.snapshot_id, "apply_discount")))
    db.flush()
    row = reload_import(db, imp)
    assert (row.resolution, row.target_file_id, row.target_symbol_id, row.evidence) == ("PENDING", None, None, None)

    # the symbol is gone; link a second import to the file only and delete the file
    other = db.scalar(select(Import.import_id).where(Import.repo_id == repo, Import.module_name == "pricing",
                                                     Import.file_id == file_id(db, main.snapshot_id,
                                                                               "tests/test_pricing.py")))
    pricing = file_id(db, main.snapshot_id, "pricing.py")
    db.execute(update(Import).where(Import.import_id == other).values(target_file_id=pricing, **LINK))
    db.flush()
    db.execute(delete(File).where(File.file_id == pricing))
    db.flush()
    row = reload_import(db, other)
    assert (row.resolution, row.target_file_id, row.evidence) == ("PENDING", None, None)


def test_deleting_the_whole_repository_still_works_with_links_and_candidates(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    call_id, target = link_call(db, repo, main)
    link_import(db, repo, main)
    db.add(ReferenceCandidate(repo_id=repo, call_id=call_id, candidate_symbol_id=target, rank=0))
    db.flush()
    db.execute(delete(Repository).where(Repository.repo_id == repo))
    db.flush()
    for model in (FunctionCall, Import, ReferenceCandidate, Symbol, File):
        assert count(db, model, repo_id=repo) == 0


def test_rewriting_a_target_file_clears_every_resolution_field_of_inbound_links(db, make_repo, write_tree):
    repo, main, root, _ = indexed(db, make_repo, write_tree)
    call_id, _ = link_call(db, repo, main)
    imp = link_import(db, repo, main)
    (root / "pricing.py").write_text("def apply_discount(price, pct):\n    return price\n")
    scan(db, repo, main.snapshot_id, root)
    assert_pending(reload_call(db, call_id))
    row = reload_import(db, imp)
    assert (row.resolution, row.evidence, row.target_file_id, row.target_symbol_id, row.resolver_version) == \
        ("PENDING", None, None, None, None)


# ------------------------------------------------------------------ candidates

def two_symbols(db, main):
    # neither is the symbol that makes the call (deleting that one would delete the call itself)
    return (symbol_id(db, main.snapshot_id, "apply_discount"), symbol_id(db, main.snapshot_id, "Cart"))


def make_ambiguous_call(db, repo, main):
    call_id = checkout_call(db, repo).call_id
    db.execute(update(FunctionCall).where(FunctionCall.call_id == call_id).values(
        resolution="AMBIGUOUS", candidate_count=2, reason_code="multiple_roots", evidence=EV))
    db.flush()
    return call_id


def test_candidates_cascade_with_their_reference_and_their_target(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    call_id = make_ambiguous_call(db, repo, main)
    a, b = two_symbols(db, main)
    db.add_all([ReferenceCandidate(repo_id=repo, call_id=call_id, candidate_symbol_id=a, rank=0, reason="r"),
                ReferenceCandidate(repo_id=repo, call_id=call_id, candidate_symbol_id=b, rank=1)])
    db.flush()
    assert count(db, ReferenceCandidate, repo_id=repo) == 2
    db.execute(delete(Symbol).where(Symbol.symbol_id == b))
    db.flush()
    assert count(db, ReferenceCandidate, repo_id=repo) == 1
    db.execute(delete(FunctionCall).where(FunctionCall.call_id == call_id))
    db.flush()
    assert count(db, ReferenceCandidate, repo_id=repo) == 0


def test_candidate_constraints(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    call_id = make_ambiguous_call(db, repo, main)
    imp = db.scalar(select(Import.import_id).where(Import.repo_id == repo).limit(1))
    a, b = two_symbols(db, main)
    f = file_id(db, main.snapshot_id, "pricing.py")
    good = dict(repo_id=repo, call_id=call_id, candidate_symbol_id=a, rank=0)
    bad = [
        dict(good, import_id=imp),                                   # two references
        dict(good, call_id=None),                                    # no reference
        dict(good, candidate_file_id=f),                             # two targets
        dict(good, candidate_symbol_id=None),                        # no target
        dict(good, rank=10), dict(good, rank=-1),                    # out of range
        dict(good, repo_id=uuid.uuid4()),                            # not a repository
    ]
    for values in bad:
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(ReferenceCandidate(**values))
                db.flush()
    db.add(ReferenceCandidate(**good))
    db.flush()
    with pytest.raises(IntegrityError):                              # one candidate per rank
        with db.begin_nested():
            db.add(ReferenceCandidate(**dict(good, candidate_symbol_id=b)))
            db.flush()
    db.add(ReferenceCandidate(repo_id=repo, import_id=imp, candidate_file_id=f, rank=0))   # file candidate on an import
    db.flush()


def test_candidate_cannot_point_into_another_repository(db, make_repo, write_tree):
    repo, main, _, _ = indexed(db, make_repo, write_tree)
    call_id = make_ambiguous_call(db, repo, main)
    other_repo, other_main, _, _ = indexed(db, make_repo, write_tree)
    foreign = symbol_id(db, other_main.snapshot_id, "apply_discount")
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(ReferenceCandidate(repo_id=repo, call_id=call_id, candidate_symbol_id=foreign, rank=0))
            db.flush()


# ------------------------------------------------------------------ parser version and change lists

def test_first_scan_lists_every_file_as_changed(db, make_repo, write_tree):
    repo, main, _, stats = indexed(db, make_repo, write_tree)
    paths = {p for _, p in stats.changed}
    assert paths == set(SAMPLE_TREE)
    assert {i for i, _ in stats.changed} == {i for (i,) in db.execute(select(File.file_id).where(File.repo_id == repo))}
    assert stats.removed == [] and stats.reparsed_for_parser == 0


def test_unchanged_rescan_changes_nothing(db, make_repo, write_tree):
    repo, main, root, _ = indexed(db, make_repo, write_tree)
    stats = scan(db, repo, main.snapshot_id, root)
    assert (stats.unchanged, stats.updated, stats.added) == (3, 0, 0) and stats.changed == []


def test_older_parser_version_triggers_reextraction_of_an_unchanged_file(db, make_repo, write_tree):
    repo, main, root, _ = indexed(db, make_repo, write_tree)
    call_id, target = link_call(db, repo, main)
    pricing = file_id(db, main.snapshot_id, "pricing.py")
    symbols_before = count(db, Symbol, file_id=pricing)
    db.execute(update(File).where(File.file_id == pricing).values(parser_version=1))
    db.flush()

    stats = scan(db, repo, main.snapshot_id, root)

    assert (stats.updated, stats.unchanged, stats.reparsed_for_parser) == (1, 2, 1)
    assert stats.changed == [(pricing, "pricing.py")]
    db.expire_all()
    assert db.get(File, pricing).parser_version == versions.parser_version("python")
    assert count(db, Symbol, file_id=pricing) == symbols_before
    assert_pending(reload_call(db, call_id))                      # the inbound link was reset


def test_null_parser_version_counts_as_stale(db, make_repo, write_tree):
    repo, main, root, _ = indexed(db, make_repo, write_tree)
    db.execute(update(File).where(File.repo_id == repo).values(parser_version=None))
    db.flush()
    stats = scan(db, repo, main.snapshot_id, root)
    assert stats.updated == 3 and stats.reparsed_for_parser == 3


def test_a_parser_bump_only_reextracts_that_language(db, make_repo, write_tree, monkeypatch):
    tree = dict(SAMPLE_TREE, **{"ui.js": "export function f() { return g(); }\n"})
    repo, main, root, _ = indexed(db, make_repo, write_tree, tree)
    monkeypatch.setitem(versions.PARSER_VERSIONS, "python", versions.PARSER_VERSIONS["python"] + 1)
    stats = scan(db, repo, main.snapshot_id, root)
    assert stats.updated == 3 and stats.unchanged == 1
    assert {p for _, p in stats.changed} == set(SAMPLE_TREE)
    stats = scan(db, repo, main.snapshot_id, root)
    assert stats.updated == 0


def test_content_change_is_not_counted_as_a_parser_reextraction(db, make_repo, write_tree):
    repo, main, root, _ = indexed(db, make_repo, write_tree)
    (root / "checkout.py").write_text("def checkout(price):\n    return price\n")
    stats = scan(db, repo, main.snapshot_id, root)
    assert (stats.updated, stats.reparsed_for_parser) == (1, 0)
    assert [p for _, p in stats.changed] == ["checkout.py"]


def test_removed_files_are_listed_with_their_module_names(db, make_repo, write_tree):
    repo, main, root, _ = indexed(db, make_repo, write_tree)
    (root / "checkout.py").unlink()
    stats = scan(db, repo, main.snapshot_id, root)
    assert stats.deleted == 1 and stats.removed == [("checkout.py", "checkout")]


def test_every_extractor_language_has_a_parser_version():
    from app.services.parser.parser_manager import EXTRACTOR_CLASSES
    assert set(EXTRACTOR_CLASSES) <= set(versions.PARSER_VERSIONS)
    assert row_mapper.parser_version("python") == versions.PARSER_VERSIONS["python"]
