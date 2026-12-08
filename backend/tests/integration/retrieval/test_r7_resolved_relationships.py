"""
R7: callers, possible callers, callees, hierarchy, file dependencies, reference evidence and resolution coverage. All of it
is read from STORED resolver results produced by the real scan pipeline; nothing is matched by name.
"""
import uuid

import pytest
from sqlalchemy import select

from app.retrieval import InvalidArgument, NotFound, read_transaction
from database.connection import SessionLocal
from database.models import File, FunctionCall, Symbol
from tests.integration.retrieval.helpers import StatementCounter, add_file, add_pr_snapshot, ingest_repo, service, url

TREE = {
    "base.py": ("class Root:\n    def run(self):\n        return 1\n\n    def stop(self):\n        return 2\n\n\n"
                "def helper():\n    return 3\n"),
    "mid.py": ("from base import Root, helper\n\n\nclass Mid(Root):\n    def run(self):\n        return super().run()\n\n"
               "    def go(self):\n        self.stop()\n        return helper()\n"),
    "app.py": ("import os\nfrom base import Root, helper\nfrom mid import Mid\n\n\ndef main(r: Root):\n    helper()\n    r.run()\n"
               "    Mid().go()\n    os.getcwd()\n    unknown_thing()\n    return helper()\n\n\nhelper()\n"),
    "tests/test_base.py": "from base import helper\n\n\ndef test_h():\n    helper()\n",
    "broken.py": "from base import helper\n\n\ndef f():\n    helper()\n    nothing_here()\n\n\nx = = 1\n",
    "hier.py": ("import abc\nfrom base import Root\n\n\nclass Child(Root):\n    pass\n\n\nclass Weird(Missing):\n    pass\n\n\n"
                "class Abs(abc.ABC):\n    pass\n\n\nclass Both(Root, abc.ABC):\n    pass\n"),
    "src/utils.py": "def u():\n    return 1\n",
    "lib/utils.py": "def u():\n    return 2\n",
    "scripts/go.py": "import utils\n\n\ndef run():\n    return utils.u()\n",
    "View.java": "class View {\n  int a() { return b(); }\n}\n",
}


@pytest.fixture()
def repo(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, TREE, "r7")


def sid(svc, path, qname):
    return [s for s in svc.list_file_symbols(path).data.symbols if s.qualified_name == qname][0].symbol_id


def view(db, real, repo):
    with read_transaction(db):
        return service(db, real.alice, repo)


def run(db, real, repo, fn):
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        return fn(svc)


# ------------------------------------------------------------------------------------------------ callers

def test_callers_are_resolved_calls_with_their_status_method_and_caveats(db, real, repo):
    env = run(db, real, repo, lambda svc: svc.get_callers(sid(svc, "base.py", "helper"), limit=200))
    d = env.data
    assert d.basis == "RESOLVED" and d.symbol.qualified_name == "helper"
    where = sorted(((c.caller_file_path, c.caller.qualified_name if c.caller else None, c.line, c.resolution) for c in d.callers),
                   key=str)
    assert where == sorted([("app.py", None, 15, "EXACT"), ("app.py", "main", 7, "EXACT"), ("app.py", "main", 12, "EXACT"),
                            ("broken.py", "f", 5, "INFERRED"), ("mid.py", "Mid.go", 10, "EXACT"),
                            ("tests/test_base.py", "test_h", 5, "EXACT")], key=str)
    assert d.totals == {"EXACT": 5, "INFERRED": 1}
    module_level = [c for c in d.callers if c.caller is None][0]
    assert module_level.caller_file_path == "app.py" and module_level.method == "import_from"
    partial = [c for c in d.callers if c.caller_file_path == "broken.py"][0]
    assert partial.parse.status == "PARTIAL" and "partial_file" in partial.caveats and partial.resolution == "INFERRED"
    assert [c.caller_is_test for c in d.callers if c.caller_file_path.startswith("tests/")] == [True]
    # unresolved / external / pending calls never appear, and neither does anything matched by name only
    assert all(c.callee_expr == "helper" for c in d.callers)


def test_callers_filters_and_paging(db, real, repo):
    def go(svc):
        h = sid(svc, "base.py", "helper")
        exact = svc.get_callers(h, status="EXACT", limit=200).data.callers
        inferred = svc.get_callers(h, status="INFERRED").data.callers
        no_tests = svc.get_callers(h, is_test=False, limit=200).data.callers
        only_tests = svc.get_callers(h, path_prefix="tests", limit=200).data.callers
        p1 = svc.get_callers(h, limit=2)
        p2 = svc.get_callers(h, limit=2, offset=2)
        p3 = svc.get_callers(h, limit=2, offset=4)
        return exact, inferred, no_tests, only_tests, p1, p2, p3
    exact, inferred, no_tests, only_tests, p1, p2, p3 = run(db, real, repo, go)
    assert len(exact) == 5 and [c.caller_file_path for c in inferred] == ["broken.py"]
    assert len(no_tests) == 5 and all(not c.caller_is_test for c in no_tests)
    assert [c.caller_file_path for c in only_tests] == ["tests/test_base.py"]
    assert (p1.page.returned, p1.page.has_more, p2.page.has_more, p3.page.returned, p3.page.has_more) == (2, True, True, 2, False)
    ids = [c.call_id for p in (p1, p2, p3) for c in p.data.callers]
    assert len(ids) == len(set(ids)) == 6                                             # stable order, no overlap


def test_callers_include_typed_super_and_constructor_calls_and_report_overrides(db, real, repo):
    def go(svc):
        return (svc.get_callers(sid(svc, "base.py", "Root.run")).data, svc.get_callers(sid(svc, "base.py", "Root.stop")).data,
                svc.get_callers(sid(svc, "mid.py", "Mid")).data, svc.get_callers(sid(svc, "mid.py", "Mid.run")).data)
    run_, stop, mid, mid_run = run(db, real, repo, go)
    by = {c.callee_expr: c for c in run_.callers}
    assert by["r.run"].resolution == "INFERRED" and "inferred_receiver_type" in by["r.run"].caveats      # typed receiver
    assert by["super().run"].method == "super_method" and by["super().run"].caller.qualified_name == "Mid.run"
    assert [r.qualified_name for r in run_.overridden_by] == ["Mid.run"] and run_.overrides == []      # a subclass may receive it
    assert [(c.callee_expr, c.method, c.resolution) for c in stop.callers] == [("self.stop", "inherited_method", "INFERRED")]
    assert [(c.callee_expr, c.method, c.resolution) for c in mid.callers] == [("Mid", "constructor", "EXACT")]
    assert [r.qualified_name for r in mid_run.overrides] == ["Root.run"] and mid_run.overridden_by == []


def test_a_symbol_nobody_calls_has_no_callers_and_other_snapshots_never_leak(db, real, repo):
    def go(svc):
        return svc.get_callers(sid(svc, "hier.py", "Child")).data
    d = run(db, real, repo, go)
    assert d.callers == [] and d.totals == {"EXACT": 0, "INFERRED": 0}
    # a PR-layer call resolved to a MAIN symbol must not show up in MAIN's callers
    with SessionLocal() as s:
        main = s.scalar(select(File).where(File.repo_id == repo.repo_id, File.file_path == "base.py"))
        target = s.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "helper"))
        from database.models import Snapshot
        base = s.scalar(select(Snapshot).where(Snapshot.repo_id == repo.repo_id, Snapshot.kind == "MAIN"))
        pr = add_pr_snapshot(s, s.get(type(repo.repo), repo.repo_id), base)
        pf = add_file(s, pr, "pr_only.py")
        s.add(FunctionCall(repo_id=repo.repo_id, source_file_id=pf.file_id, called_name="helper", resolution="EXACT",
                           target_symbol_id=target, evidence={"v": 1, "method": "x"}, resolution_method="x", line_number=1))
        s.commit()
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        assert all(c.caller_file_path != "pr_only.py" for c in svc.get_callers(sid(svc, "base.py", "helper"), limit=200).data.callers)


# ------------------------------------------------------------------------------------------- possible callers

def test_ambiguous_calls_are_possible_callers_never_callers(db, real, repo):
    def go(svc):
        out = {}
        for path in ("src/utils.py", "lib/utils.py"):
            u = sid(svc, path, "u")
            out[path] = (svc.get_callers(u).data, svc.get_possible_callers(u).data)
        return out
    got = run(db, real, repo, go)
    for path, (callers, possible) in got.items():
        assert callers.callers == [] and callers.totals == {"EXACT": 0, "INFERRED": 0}
        (p,) = possible.possible_callers
        assert (p.caller.qualified_name, p.caller_file_path, p.reason, p.candidate_count) == ("run", "scripts/go.py", "multiple_roots", 2)
        assert sorted(c.file_path for c in p.candidates) == ["lib/utils.py", "src/utils.py"]
    assert possible.basis == "AMBIGUOUS_CANDIDATE" and "None of them is a verified caller" in possible.note


# --------------------------------------------------------------------------------------------------- callees

def test_callees_separate_resolved_external_ambiguous_and_unresolved(db, real, repo):
    def go(svc):
        main = sid(svc, "app.py", "main")
        return svc.get_callees(main).data, svc.list_symbol_calls(main).data, svc.get_callees(sid(svc, "scripts/go.py", "run")).data
    d, raw, go_ = run(db, real, repo, go)
    assert d.total_calls == len(raw) == 7
    targets = {t.symbol.qualified_name: t for t in d.resolved}
    assert (targets["helper"].call_count, targets["helper"].exact_count, targets["helper"].lines) == (2, 2, [7, 12])
    assert (targets["Root.run"].inferred_count, targets["Mid"].exact_count, targets["Mid.go"].inferred_count) == (1, 1, 1)
    assert [(e.qualname, e.origin, e.call_count) for e in d.external] == [("os.getcwd", "stdlib", 1)]
    assert d.unresolved_by_reason == {"name_not_found": 1} and d.ambiguous_count == 0 and d.pending_count == 0
    assert go_.ambiguous_count == 1 and go_.resolved == [] and go_.total_calls == 1


# ------------------------------------------------------------------------------------------------ hierarchy

def test_hierarchy_links_external_and_unresolved_bases_and_overrides(db, real, repo):
    def go(svc):
        return {name: svc.get_hierarchy(sid(svc, path, name)).data for path, name in
                (("base.py", "Root"), ("hier.py", "Child"), ("hier.py", "Weird"), ("hier.py", "Abs"), ("hier.py", "Both"),
                 ("mid.py", "Mid.run"), ("base.py", "Root.run"))}
    h = run(db, real, repo, go)
    assert sorted(s.qualified_name for s in h["Root"].subclasses) == ["Both", "Child", "Mid"] and h["Root"].bases == []
    assert [(b.text, b.status, b.symbol.qualified_name if b.symbol else None) for b in h["Child"].bases] == [("Root", "EXACT", "Root")]
    assert [(b.text, b.status, b.symbol) for b in h["Weird"].bases] == [("Missing", "UNRESOLVED", None)]
    assert [(b.text, b.status) for b in h["Abs"].bases] == [("abc.ABC", "EXTERNAL")]
    assert [(b.index, b.text, b.status) for b in h["Both"].bases] == [(0, "Root", "EXACT"), (None, "abc.ABC", "EXTERNAL")]
    assert [r.qualified_name for r in h["Mid.run"].overrides] == ["Root.run"]
    assert [r.qualified_name for r in h["Root.run"].overridden_by] == ["Mid.run"] and h["Root.run"].subclasses == []


# ------------------------------------------------------------------------------------------ file dependencies

def test_file_dependencies_and_dependents(db, real, repo):
    def go(svc):
        return (svc.get_file_dependencies("app.py").data, svc.get_file_dependents("base.py", limit=200).data,
                svc.get_file_dependents("src/utils.py").data, svc.get_file_dependencies("scripts/go.py").data)
    deps, dependents, utils_dependents, go_deps = run(db, real, repo, go)
    assert [(d.file_path, d.import_count, d.statuses) for d in deps.dependencies] == [
        ("base.py", 2, {"EXACT": 2}), ("mid.py", 1, {"EXACT": 1})]
    assert [(e.module, e.origin) for e in deps.external] == [("os", "stdlib")] and deps.total_imports == 4
    assert [d.file_path for d in dependents.dependents] == ["app.py", "broken.py", "hier.py", "mid.py", "tests/test_base.py"]
    assert dependents.possible_dependents == []
    assert utils_dependents.dependents == [] and [d.file_path for d in utils_dependents.possible_dependents] == ["scripts/go.py"]
    assert go_deps.dependencies == [] and [(a.module, a.reason, sorted(a.candidate_paths)) for a in go_deps.ambiguous] == [
        ("utils", "multiple_roots", ["lib/utils.py", "src/utils.py"])]


# ------------------------------------------------------------------------------------------------- evidence

def test_reference_evidence_documents_the_proof(db, real, repo):
    def go(svc):
        call = [c for c in svc.get_callers(sid(svc, "base.py", "helper"), limit=200).data.callers if c.caller_file_path == "mid.py"][0]
        amb = svc.get_possible_callers(sid(svc, "src/utils.py", "u")).data.possible_callers[0]
        unres = [c for c in svc.list_symbol_calls(sid(svc, "app.py", "main")).data if c.called_name == "unknown_thing"][0]
        imp = [i for i in svc.list_file_imports("app.py").data if i.module == "base" and i.imported_name == "Root"][0]
        amb_imp = svc.list_file_imports("scripts/go.py").data[0]
        return (svc.get_call_evidence(call.call_id).data, svc.get_call_evidence(amb.call_id).data,
                svc.get_call_evidence(unres.call_id).data, svc.get_import_evidence(imp.import_id).data,
                svc.get_import_evidence(amb_imp.import_id).data)
    ok, amb, unres, imp, amb_imp = run(db, real, repo, go)
    assert (ok.reference_kind, ok.resolved, ok.resolution, ok.method) == ("CALL", True, "EXACT", "import_from")
    assert ok.target.symbol.qualified_name == "helper" and ok.resolver_version == 4 and ok.resolved_at is not None
    assert ok.evidence["steps"][0] == {"k": "call", "file": "mid.py", "line": 10, "expr": "helper"} and ok.evidence["target_key"]["path"] == "base.py"
    assert (amb.resolved, amb.resolution, amb.reason_code, amb.candidate_count, amb.target) == (False, "AMBIGUOUS", "multiple_roots", 2, None)
    assert sorted(c.symbol.file_path for c in amb.candidates) == ["lib/utils.py", "src/utils.py"]
    assert (unres.resolved, unres.reason_code, unres.target, unres.candidates) == (False, "name_not_found", None, [])
    assert unres.evidence["steps"][0]["k"] == "call"
    assert imp.reference_kind == "IMPORT" and imp.resolved and imp.target.file_path == "base.py"
    assert imp.target.symbol.qualified_name == "Root"                           # `from base import Root`: the member, in that file
    assert amb_imp.resolution == "AMBIGUOUS" and sorted(c.file_path for c in amb_imp.candidates) == ["lib/utils.py", "src/utils.py"]


def test_pending_references_have_no_evidence_yet(no_java_resolver, db, real, repo):
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        js = svc.list_file_calls("View.java").data[0]
        e = svc.get_call_evidence(js.call_id).data
    assert (e.resolution, e.resolved, e.evidence, e.method, e.resolver_version) == ("PENDING", False, None, None, None)


# ------------------------------------------------------------------------------------------------ coverage

def test_summary_reports_resolution_coverage_and_why_the_rest_is_not_resolved(no_java_resolver, db, real, repo):
    with read_transaction(db):
        d = service(db, real.alice, repo).get_repository_summary().data
    c = d.resolution
    assert c.calls.total == d.counts.calls_total and c.calls.by_status == d.counts.calls_by_resolution
    assert {"EXACT", "INFERRED", "EXTERNAL", "UNRESOLVED", "AMBIGUOUS", "PENDING"} == set(c.calls.by_status)
    assert c.calls.reasons == {"name_not_found": 1, "partial_file": 1, "multiple_roots": 1}
    assert c.calls.affected_by_incomplete_files == 1                              # `nothing_here()` in the PARTIAL file
    assert c.calls.pending_by_language == {"java": 1}                             # nobody has attempted Java (no resolver yet)
    attempted = c.calls.total - 1
    assert c.calls.classified_fraction == round((c.calls.by_status["EXACT"] + c.calls.by_status["INFERRED"] + c.calls.by_status["EXTERNAL"]) / attempted, 4)
    assert c.imports.pending_by_language == {} and set(c.imports.by_status) <= {"EXACT", "EXTERNAL", "AMBIGUOUS", "UNRESOLVED", "INFERRED"}
    assert c.hierarchy.edges_by_type == {"INHERITS": 3, "OVERRIDES": 1}
    assert c.hierarchy.bases_not_linked_by_status == {"EXTERNAL": 2, "UNRESOLVED": 1}
    assert c.resolver_versions == {"4": c.calls.total - 1 + c.imports.total}


def test_summary_without_a_ready_snapshot_has_no_coverage(db, world):
    from tests.integration.retrieval.helpers import add_repo, link
    repo = add_repo(db, "fresh")
    link(db, world.alice, repo)
    db.commit()
    from app.retrieval import RetrievalService, authorize_repository
    with read_transaction(db):
        d = RetrievalService(db, authorize_repository(db, world.alice, repo.github_repo_id)).get_repository_summary().data
    assert d.resolution is None and d.counts is None


# ------------------------------------------------------------------------------- errors, isolation, cost

def test_ids_are_validated_and_never_cross_repositories(db, real, repo, tmp_path):
    other = ingest_repo(db, tmp_path, real.bob, TREE, "r7-bob")
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        mine = sid(svc, "base.py", "helper")
        call_id = svc.get_callers(mine).data.callers[0].call_id
        import_id = svc.list_file_imports("app.py").data[0].import_id
    with read_transaction(db):
        bob = service(db, real.bob, other)
        for fn, bad in ((bob.get_callers, mine), (bob.get_possible_callers, mine), (bob.get_callees, mine), (bob.get_hierarchy, mine),
                        (bob.get_call_evidence, call_id), (bob.get_import_evidence, import_id)):
            with pytest.raises(NotFound):
                fn(bad)
        theirs = sid(bob, "base.py", "helper")
        assert theirs != mine and bob.get_callers(theirs).data.totals == {"EXACT": 5, "INFERRED": 1}
        for fn in (bob.get_callers, bob.get_callees, bob.get_hierarchy, bob.get_call_evidence, bob.get_import_evidence):
            with pytest.raises(InvalidArgument):
                fn("not-a-uuid")
            with pytest.raises(NotFound):
                fn(str(uuid.uuid4()))
        with pytest.raises(NotFound):
            bob.get_call_evidence(theirs)                       # a symbol id is not a call id
        with pytest.raises(InvalidArgument):
            bob.get_callers(theirs, status="PENDING")
        with pytest.raises(NotFound):
            bob.get_file_dependents("nope.py")


def test_query_counts_do_not_grow_with_the_repository(db, engine, real, tmp_path):
    big_tree = {**TREE, **{f"extra/m{i}.py": f"from base import helper\n\n\ndef f{i}():\n    return helper()\n" for i in range(40)}}
    big = ingest_repo(db, tmp_path, real.alice, big_tree, "r7-big")
    small = ingest_repo(db, tmp_path, real.alice, TREE, "r7-small")

    def measure(ingested):
        out = []
        with read_transaction(db):
            svc = service(db, real.alice, ingested)
            h, m = sid(svc, "base.py", "helper"), sid(svc, "app.py", "main")
            for fn in (lambda: svc.get_callers(h), lambda: svc.get_possible_callers(h), lambda: svc.get_callees(m),
                       lambda: svc.get_hierarchy(sid(svc, "base.py", "Root")), lambda: svc.get_file_dependencies("app.py"),
                       lambda: svc.get_file_dependents("base.py")):
                with StatementCounter(engine) as c:
                    fn()
                out.append(c.count)
        return out
    a, b = measure(small), measure(big)
    print("statements per call (callers, possible, callees, hierarchy, dependencies, dependents):", a, b)
    assert a == b and max(a) <= 8


# ----------------------------------------------------------------------------------------------------- HTTP

def test_http_contract_and_errors(client, real, repo):
    with SessionLocal() as s:
        base = s.scalar(select(Symbol.symbol_id).join(File, File.file_id == Symbol.file_id)
                        .where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "helper"))
    h = str(base)
    r = client.alice.get(url(repo, f"symbols/{h}/callers"), params={"limit": 2})
    assert r.status_code == 200
    body = r.json()
    assert body["data"]["basis"] == "RESOLVED" and body["page"]["limit"] == 2 and body["page"]["has_more"] is True
    assert {"symbol", "callers", "totals", "overridden_by", "overrides", "note"} <= set(body["data"])
    assert all(c["reference_kind"] == "RESOLVED_CALL" for c in body["data"]["callers"])
    for tail in ("possible-callers", "callees", "hierarchy"):
        assert client.alice.get(url(repo, f"symbols/{h}/{tail}")).status_code == 200
    assert client.alice.get(url(repo, "file/dependencies"), params={"path": "app.py"}).json()["data"]["basis"] == "RESOLVED"
    assert client.alice.get(url(repo, "file/dependents"), params={"path": "base.py"}).status_code == 200
    cid = body["data"]["callers"][0]["call_id"]
    assert client.alice.get(url(repo, f"references/calls/{cid}/evidence")).json()["data"]["reference_kind"] == "CALL"
    assert client.alice.get(url(repo, f"symbols/{h}/callers"), params={"status": "PENDING"}).status_code == 422
    assert client.alice.get(url(repo, "symbols/not-a-uuid/callers")).status_code == 422
    assert client.alice.get(url(repo, f"symbols/{uuid.uuid4()}/callers")).status_code == 404
    assert client.alice.get(url(repo, "file/dependencies"), params={"path": "missing.py"}).status_code == 404
    assert client.alice.get(url(repo, "file/dependents"), params={"path": "../x"}).status_code in (404, 422)
    assert client.bob.get(url(repo, f"symbols/{h}/callers")).status_code == 404
    assert client.anon.get(url(repo, f"symbols/{h}/callers")).status_code in (401, 403)


# --------------------------------------------------------------------- states the filters exist for (defence in depth)

def test_pending_calls_are_counted_as_pending_not_as_unresolved(no_java_resolver, db, real, repo):
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        d = svc.get_callees(sid(svc, "View.java", "View.a")).data
    assert (d.total_calls, d.pending_count, d.unresolved_by_reason, d.ambiguous_count, d.resolved, d.external) == (1, 1, {}, 0, [], [])


def test_a_candidate_row_on_a_resolved_call_does_not_make_it_a_possible_call(db, real, repo):
    with SessionLocal() as s:
        from database.models import ReferenceCandidate
        helper = s.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "helper"))
        root = s.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "Root"))
        call = s.scalar(select(FunctionCall).where(FunctionCall.repo_id == repo.repo_id, FunctionCall.target_symbol_id == helper))
        s.add(ReferenceCandidate(repo_id=repo.repo_id, call_id=call.call_id, candidate_symbol_id=root, rank=0))
        s.commit()
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        assert svc.get_possible_callers(sid(svc, "base.py", "Root")).data.possible_callers == []     # it is EXACT, not AMBIGUOUS


def test_unresolved_hierarchy_edges_are_not_relationships(db, real, repo):
    with SessionLocal() as s:
        from database.models import Relationship
        a = s.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "Child"))
        b = s.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "Weird"))
        s.add(Relationship(repo_id=repo.repo_id, source_symbol_id=a, target_symbol_id=b, relationship_type="OVERRIDES",
                           resolution="UNRESOLVED"))
        s.commit()
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        h = svc.get_hierarchy(sid(svc, "hier.py", "Child")).data
        c = svc.get_callers(sid(svc, "hier.py", "Weird")).data
    assert h.overrides == [] and c.overridden_by == []


def test_a_file_that_imports_itself_neither_depends_on_nor_is_a_dependent_of_itself(db, real, tmp_path):
    repo = ingest_repo(db, tmp_path, real.alice, {"selfimp.py": "import selfimp\n\n\ndef f():\n    return 1\n"}, "r7-self")
    with read_transaction(db):
        svc = service(db, real.alice, repo)
        deps = svc.get_file_dependencies("selfimp.py").data
        dependents = svc.get_file_dependents("selfimp.py").data
    assert deps.total_imports == 1 and deps.dependencies == [] and dependents.dependents == []


def test_pr_layer_rows_do_not_count_in_the_main_coverage(db, real, repo):
    with read_transaction(db):
        before = service(db, real.alice, repo).get_repository_summary().data.resolution
    with SessionLocal() as s:
        from database.models import Snapshot
        base = s.scalar(select(Snapshot).where(Snapshot.repo_id == repo.repo_id, Snapshot.kind == "MAIN"))
        pr = add_pr_snapshot(s, s.get(type(repo.repo), repo.repo_id), base)
        pf = add_file(s, pr, "pr_only.py")
        target = s.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "helper"))
        s.add(FunctionCall(repo_id=repo.repo_id, source_file_id=pf.file_id, called_name="helper", resolution="EXACT",
                           target_symbol_id=target, evidence={"v": 1, "method": "x"}, resolution_method="x", line_number=1,
                           resolver_version=99))
        s.commit()
    with read_transaction(db):
        after = service(db, real.alice, repo).get_repository_summary().data.resolution
    assert after == before and "99" not in after.resolver_versions
