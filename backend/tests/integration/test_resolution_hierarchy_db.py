"""R4 on a real PostgreSQL: class-hierarchy edges and base records stored through the shared, generic sink."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select, text

from app.resolution.loader import load_layer
from app.resolution.python.resolver import RESOLVER_VERSION, PythonResolver
from app.resolution.service import resolve_snapshot
from app.resolution.sink import write_hierarchy
from app.resolution.types import BaseResolution, HierarchyResult, Resolution
from database.models import File, Relationship, Scan, Symbol, UnresolvedReference
from tests.benchmarks.resolution.harness.languages import PYTHON
from tests.benchmarks.resolution.harness.raw import load_facts

from .test_schema_v2 import count, make_main, scan

TREE = {
    "base.py": "class Root:\n    def run(self):\n        return 1\n\n    def stop(self):\n        return 2\n",
    "child.py": ("import abc\nimport sys\nfrom base import Root\n\n\nclass Child(Root):\n    def run(self):\n        return super().run()\n\n"
                 "    def extra(self):\n        return self.stop()\n\n\nclass Weird(Missing):\n    pass\n\n\nclass Abs(abc.ABC):\n    pass\n\n\n"
                 "if sys.platform == 'x':\n    class Opt(Root):\n        pass\nelse:\n    class Opt(Abs):\n        pass\n\n\nclass User(Opt):\n    pass\n\n\n"
                 "def uses():\n    return undefined_thing()\n"),
}


def indexed(db, make_repo, write_tree, tree=None):
    repo = make_repo()
    main = make_main(db, repo)
    root = write_tree(tree or TREE)
    scan(db, repo, main.snapshot_id, root)
    return repo, main, root


def py(stats):
    return stats.resolvers["python"]


def edges(db, repo, kind=None):
    q = (select(Relationship.relationship_type, Symbol.qualified_name, Relationship.target_symbol_id, Relationship.resolution)
         .join(Symbol, (Symbol.repo_id == Relationship.repo_id) & (Symbol.symbol_id == Relationship.source_symbol_id))
         .where(Relationship.repo_id == repo))
    if kind:
        q = q.where(Relationship.relationship_type == kind)
    out = set()
    for typ, src, tgt, res in db.execute(q):
        target = db.get(Symbol, tgt).qualified_name
        out.add((typ, src, target, res))
    return out


def base_rows(db, repo):
    return sorted(db.execute(select(Symbol.qualified_name, UnresolvedReference.reference_name, UnresolvedReference.resolution_status)
                             .join(Symbol, (Symbol.repo_id == UnresolvedReference.repo_id) & (Symbol.symbol_id == UnresolvedReference.source_symbol_id))
                             .where(UnresolvedReference.repo_id == repo, UnresolvedReference.reference_type == "BASE_CLASS")).all())


def test_edges_and_base_records_are_stored(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    stats = py(resolve_snapshot(db, repo, main.snapshot_id))
    db.flush()
    assert edges(db, repo) == {("INHERITS", "Child", "Root", "EXACT"), ("INHERITS", "Opt", "Root", "EXACT"),
                               ("INHERITS", "Opt", "Abs", "EXACT"), ("OVERRIDES", "Child.run", "Root.run", "EXACT")}
    # User(Opt): Opt has two definitions -> an ambiguous base is recorded rather than linked; external/unresolved too
    rows = {(c, n): st for c, n, st in base_rows(db, repo)}
    assert rows == {("Abs", "abc.ABC"): "EXTERNAL", ("Weird", "Missing"): "UNRESOLVED", ("User", "Opt"): "AMBIGUOUS"}
    rel = db.scalar(select(Relationship).where(Relationship.repo_id == repo, Relationship.relationship_type == "OVERRIDES"))
    assert (rel.resolution_method, rel.resolver_version) == ("override", RESOLVER_VERSION)
    assert rel.evidence["target_key"] == {"path": "base.py", "qualified_name": "Root.run"} and rel.line_number == 7
    assert dict(stats.bases) == {"EXACT": 3, "EXTERNAL": 1, "UNRESOLVED": 1, "AMBIGUOUS": 1} and stats.overrides == 1


def test_the_parsers_own_unresolved_reference_rows_are_left_alone(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    before = sorted(db.execute(select(UnresolvedReference.reference_id).where(
        UnresolvedReference.repo_id == repo, UnresolvedReference.reference_type != "BASE_CLASS")).scalars())
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    after = sorted(db.execute(select(UnresolvedReference.reference_id).where(
        UnresolvedReference.repo_id == repo, UnresolvedReference.reference_type != "BASE_CLASS")).scalars())
    assert before == after and before                 # the free name `undefined_thing` is a parser row, kept


def test_database_and_in_memory_hierarchies_are_identical(db, make_repo, write_tree):
    repo, main, root = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    facts = load_facts(root, PYTHON)
    result = PythonResolver(facts.view).resolve_hierarchy()
    q = lambda s: facts.view.symbols[s].qualified_name                                           # noqa: E731
    expected = {("INHERITS", q(b.class_symbol_id), q(b.resolution.target_symbol_id), b.resolution.status)
                for b in result.bases if b.resolution.target_symbol_id}
    expected |= {("OVERRIDES", q(o.method_id), q(o.overridden_id), o.status) for o in result.overrides}
    assert edges(db, repo) == expected


def test_second_run_writes_nothing(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    ids = sorted(db.execute(select(Relationship.relationship_id).where(Relationship.repo_id == repo)).scalars())
    refs = sorted(db.execute(select(UnresolvedReference.reference_id).where(UnresolvedReference.repo_id == repo)).scalars())
    h = py(resolve_snapshot(db, repo, main.snapshot_id)).hierarchy_write
    db.flush()
    assert (h.edges_added, h.edges_updated, h.edges_removed) == (0, 0, 0) and h.edges_unchanged == 4
    assert ids == sorted(db.execute(select(Relationship.relationship_id).where(Relationship.repo_id == repo)).scalars())
    assert refs == sorted(db.execute(select(UnresolvedReference.reference_id).where(UnresolvedReference.repo_id == repo)).scalars())


def test_changes_to_the_hierarchy_add_update_and_remove_edges(db, make_repo, write_tree):
    repo, main, root = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    assert ("OVERRIDES", "Child.run", "Root.run", "EXACT") in edges(db, repo)

    # 1. Child stops overriding run(): the override edge disappears
    src = (root / "child.py").read_text().replace("    def run(self):\n        return super().run()\n\n", "")
    (root / "child.py").write_text(src)
    scan(db, repo, main.snapshot_id, root)
    h = py(resolve_snapshot(db, repo, main.snapshot_id)).hierarchy_write
    db.flush()
    assert "OVERRIDES" not in {e[0] for e in edges(db, repo)}
    assert h.edges_added == 3            # child.py was rewritten, so persistence dropped its edges; the resolver re-created them

    # 2. the base class disappears from base.py: Child's INHERITS edge becomes a recorded unresolved base
    (root / "base.py").write_text("class Other:\n    pass\n")
    scan(db, repo, main.snapshot_id, root)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    assert edges(db, repo) == {("INHERITS", "Opt", "Abs", "EXACT")}                  # only the base that still exists
    rows = {(c, n): st for c, n, st in base_rows(db, repo)}
    assert rows[("Child", "Root")] == "UNRESOLVED" and rows[("Opt", "Root")] == "UNRESOLVED"

    # 3. it comes back
    (root / "base.py").write_text(TREE["base.py"])
    scan(db, repo, main.snapshot_id, root)
    resolve_snapshot(db, repo, main.snapshot_id)
    db.flush()
    assert ("INHERITS", "Child", "Root", "EXACT") in edges(db, repo) and ("Child", "Root") not in {(c, n) for c, n, _ in base_rows(db, repo)}


def test_identical_repositories_never_link_hierarchies_across(db, make_repo, write_tree):
    a, a_main, _ = indexed(db, make_repo, write_tree)
    b, b_main, _ = indexed(db, make_repo, write_tree)
    resolve_snapshot(db, a, a_main.snapshot_id)
    resolve_snapshot(db, b, b_main.snapshot_id)
    db.flush()
    crossing = db.scalar(text("""SELECT count(*) FROM relationships r JOIN symbols s ON s.symbol_id = r.source_symbol_id
                                 JOIN symbols t ON t.symbol_id = r.target_symbol_id WHERE s.repo_id <> t.repo_id OR r.repo_id <> s.repo_id"""))
    assert crossing == 0 and edges(db, a) == edges(db, b) and edges(db, a)


def test_the_sink_refuses_symbols_outside_the_layer(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    other, other_main, _ = indexed(db, make_repo, write_tree)
    own = load_layer(db, repo, main.snapshot_id, "python")
    foreign = PythonResolver(load_layer(db, other, other_main.snapshot_id, "python")).resolve_hierarchy()
    assert foreign.bases
    with pytest.raises(ValueError):
        write_hierarchy(db, repo, own.symbols.keys(), foreign, version=1)
    assert count(db, Relationship, repo_id=repo) == 0


def test_a_base_resolution_cannot_link_to_a_file():
    import uuid
    ev = {"v": 1, "method": "m"}
    with pytest.raises(ValueError):
        BaseResolution(uuid.uuid4(), 0, "X", 1, "INHERITS", Resolution("EXACT", "m", ev, target_file_id=uuid.uuid4()))
    with pytest.raises(ValueError):
        BaseResolution(uuid.uuid4(), 0, "X", 1, "BOGUS", Resolution("EXTERNAL", "m", ev))


def test_scan_stats_include_the_hierarchy(db, make_repo, write_tree):
    repo, main, _ = indexed(db, make_repo, write_tree)
    s = Scan(repo_id=repo, snapshot_id=main.snapshot_id, scan_type="FULL", status="COMPLETED", to_commit_sha="a" * 40)
    db.add(s)
    db.flush()
    resolve_snapshot(db, repo, main.snapshot_id, scan_id=s.scan_id)
    db.flush()
    db.expire_all()
    stored = db.get(Scan, s.scan_id).resolution_stats["resolvers"]["python"]
    assert stored["bases"]["AMBIGUOUS"] == 1 and stored["overrides"] == 1 and stored["rows_written"]["hierarchy_edges"] == 4
