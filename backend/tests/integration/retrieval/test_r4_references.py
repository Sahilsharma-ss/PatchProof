"""R4: raw calls, imports and name-only call-site search. Nothing here may claim a call is resolved by name."""
import uuid

import pytest
from sqlalchemy import select as sa_select, update
from sqlalchemy.exc import IntegrityError

from app.retrieval import InvalidArgument, NotFound, limits, read_transaction
from database.models.function_call import FunctionCall
from database.models.snapshot import Snapshot
from tests.integration.retrieval.helpers import (StatementCounter, add_file, add_pr_snapshot, ingest_repo, service,
                                                 url)

R4_TREE = {
    "mod.py": '''
import os, sys as system
from . import sibling
from .pkg import thing as other
from ..up import *
from typing import TYPE_CHECKING
try:
    import ujson as json
except ImportError:
    import json
if TYPE_CHECKING:
    from .models import Invoice

x = os.getcwd()

def run(a):
    r = other(a, key=1, *a, **{})
    return system.exit(len(r)) if r else helper()
''',
    "app.mjs": 'import def, { a as b, c } from "./lib.js";\nimport * as ns from "../x.js";\nimport "./side.js";\n'
               'export async function go(){ const u = await fetch("/x"); return new Map(); }\n',
    "Main.java": "package p;\nimport java.util.List;\nimport static java.lang.Math.max;\nimport static java.util.Collections.*;\n"
                 "class Main { void m(){ max(1,2); List.of(); Runnable r = this::m; } }\n",
    "uni.py": 's = "ééé€€"; foo(1)\n',
}
DUP_TREE = {
    "a.py": "def helper():\n    return 1\n",
    "b.py": "def helper():\n    return 2\n",
    "c.py": "from a import helper\n\ndef use():\n    return helper()\n",
}


@pytest.fixture()
def refs(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, R4_TREE, "refs")


@pytest.fixture()
def dup(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, DUP_TREE, "dup")


def sym(svc, path, qname):
    return [s for s in svc.list_file_symbols(path).data.symbols if s.qualified_name == qname][0].symbol_id


def flags(call):
    return sorted(k for k, v in call.flags.model_dump().items() if v)


# ------------------------------------------------------------------------- raw calls

def test_calls_made_by_a_symbol_keep_their_raw_facts_next_to_the_resolution(db, real, refs):
    with read_transaction(db):
        svc = service(db, real.alice, refs)
        env = svc.list_symbol_calls(sym(svc, "mod.py", "run"))
    calls = env.data
    assert [c.called_name for c in calls] == ["other", "exit", "len", "helper"]          # source order
    assert [(c.line, c.source_symbol) for c in calls] == [(17, "run"), (18, "run"), (18, "run"), (18, "run")]
    assert [c.column_byte for c in calls] == [8, 11, 23, 41]
    for c in calls:
        assert c.reference_kind == "RAW"                                  # the raw facts above are unchanged by resolution
        assert c.resolved is False and c.target_symbol_id is None         # nothing here resolves to a repository symbol
    other, exit_, len_, helper = calls
    # `other` comes from a relative import in a top-level script (beyond the top package); `system` is `import sys as system`;
    # `len` and `helper` could come from `from ..up import *`, whose content is unknown, so neither is claimed
    assert [(c.resolution, c.resolution_method) for c in calls] == [
        ("UNRESOLVED", "import_from"), ("EXTERNAL", "stdlib"), ("UNRESOLVED", "call"), ("UNRESOLVED", "call")]
    other, exit_, _, helper = calls
    assert (other.call_kind, other.receiver, other.callee_expr) == ("NAME", None, "other")
    assert (exit_.call_kind, exit_.receiver, exit_.callee_expr) == ("ATTRIBUTE", "system", "system.exit")
    assert other.arguments == ["a", "*a", "key=1", "**{}"] and other.arg_count == 2 and other.keyword_names == ["key", "**"]
    assert helper.arguments == [] and env.page.returned == 4


def test_file_calls_include_module_level_calls(db, real, refs):
    with read_transaction(db):
        calls = service(db, real.alice, refs).list_file_calls("mod.py").data
    assert [(c.called_name, c.source_symbol) for c in calls] == [
        ("getcwd", None), ("other", "run"), ("exit", "run"), ("len", "run"), ("helper", "run")]
    assert calls[0].source_symbol_id is None and calls[0].receiver == "os" and calls[0].line == 14


def test_call_flags_across_languages(db, real, refs):
    with read_transaction(db):
        svc = service(db, real.alice, refs)
        js = {c.called_name: c for c in svc.list_file_calls("app.mjs").data}
        java = {c.called_name: c for c in svc.list_file_calls("Main.java").data}
    assert flags(js["fetch"]) == ["is_await"] and flags(js["Map"]) == ["is_constructor"]
    assert flags(java["m"]) == ["is_method_ref", "is_self_call"] and java["m"].receiver == "this"
    assert flags(java["max"]) == [] and java["of"].receiver == "List"


def test_column_is_reported_in_utf8_bytes_and_labelled_as_such(db, real, refs):
    src = 's = "ééé€€"; foo(1)\n'
    with read_transaction(db):
        call = service(db, real.alice, refs).list_file_calls("uni.py").data[0]
    assert call.called_name == "foo"
    expected_bytes = len(src[: src.index("foo")].encode("utf-8"))                         # 5 + 3*2 + 2*3 + 3 = 20
    assert call.column_byte == expected_bytes == 20
    assert call.column_byte != src.index("foo") == 13                                     # not a character offset


def test_argument_output_is_bounded(db, real, tmp_path):
    big = "f(" + ", ".join(f"a{i}" for i in range(80)) + ")\ng('" + "x" * 600 + "')\n"
    ing = ingest_repo(db, tmp_path, real.alice, {"args.py": big}, "args")
    with read_transaction(db):
        f, g = service(db, real.alice, ing).list_file_calls("args.py").data
    assert len(f.arguments) == limits.CALL_ARGUMENT_MAX_COUNT and f.arg_count == 80      # the count cap
    assert 0 < len(g.arguments[0]) <= limits.CALL_ARGUMENT_MAX_CHARS                     # the extractor also clips

    # Retrieval has its own cap that does not depend on the extractor: store oversized values directly.
    set_resolution(db, g.call_id, arguments=["y" * 900] + [f"p{i}" for i in range(120)])
    with read_transaction(db):
        g2 = [c for c in service(db, real.alice, ing).list_file_calls("args.py").data if c.call_id == g.call_id][0]
    assert len(g2.arguments) == limits.CALL_ARGUMENT_MAX_COUNT
    assert len(g2.arguments[0]) == limits.CALL_ARGUMENT_MAX_CHARS


def test_calls_from_partial_files_say_so(db, real):
    with read_transaction(db):
        calls = service(db, real.alice, real.alpha).list_file_calls("legacy.py").data
    helper = next(c for c in calls if c.called_name == "helper")
    assert helper.parse.status == "PARTIAL" and helper.parse.complete is False and "recovered" in helper.parse.message
    assert helper.source_symbol == "after_old"


def test_call_pagination_and_errors(db, real, refs):
    with read_transaction(db):
        svc = service(db, real.alice, refs)
        everything = svc.list_file_calls("mod.py", limit=200).data
        p1, p2 = svc.list_file_calls("mod.py", limit=3), svc.list_file_calls("mod.py", limit=3, offset=3)
        assert [c.call_id for c in p1.data + p2.data] == [c.call_id for c in everything]
        assert p1.page.has_more and not p2.page.has_more
        for bad in ("nope.py", "../mod.py", "", None):
            with pytest.raises((NotFound, InvalidArgument)):
                svc.list_file_calls(bad)
        with pytest.raises(NotFound):
            svc.list_symbol_calls(str(uuid.uuid4()))
        with pytest.raises(InvalidArgument):
            svc.list_symbol_calls("not-a-uuid")
        with pytest.raises(InvalidArgument):
            svc.list_file_calls("mod.py", limit=0)


# ---------------------------------------------------------------------------- imports

def test_python_imports(db, real, refs):
    with read_transaction(db):
        imports = service(db, real.alice, refs).list_file_imports("mod.py").data
    got = [(i.line, i.module, i.imported_name, i.alias) for i in imports]
    assert got == [(2, "os", None, None), (2, "sys", None, "system"), (3, ".", "sibling", None),
                   (4, ".pkg", "thing", "other"), (5, "..up", "*", None), (6, "typing", "TYPE_CHECKING", None),
                   (8, "ujson", None, "json"), (10, "json", None, None), (12, ".models", "Invoice", None)]
    by = {(i.module, i.imported_name): i for i in imports}
    assert (by[(".", "sibling")].is_relative, by[(".", "sibling")].relative_level) == (True, 1)
    assert (by[("..up", "*")].is_star, by[("..up", "*")].relative_level) == (True, 2)
    assert by[("ujson", None)].is_conditional and by[("json", None)].is_conditional and not by[("os", None)].is_conditional
    assert by[(".models", "Invoice")].is_type_checking and not by[("typing", "TYPE_CHECKING")].is_type_checking
    assert all(i.reference_kind == "RAW" and i.resolved is False for i in imports)          # none links into the repository
    assert {(i.module, i.imported_name): i.resolution for i in imports} == {
        ("os", None): "EXTERNAL", ("sys", None): "EXTERNAL", (".", "sibling"): "UNRESOLVED", (".pkg", "thing"): "UNRESOLVED",
        ("..up", "*"): "UNRESOLVED", ("typing", "TYPE_CHECKING"): "EXTERNAL", ("ujson", None): "EXTERNAL",
        ("json", None): "EXTERNAL", (".models", "Invoice"): "UNRESOLVED"}


def test_javascript_and_java_imports(db, real, refs):
    with read_transaction(db):
        svc = service(db, real.alice, refs)
        js = svc.list_file_imports("app.mjs").data
        java = svc.list_file_imports("Main.java").data
    assert [(i.module, i.imported_name, i.alias) for i in js] == [
        ("./lib.js", "a", "b"), ("./lib.js", "c", None), ("./lib.js", "default", "def"),
        ("../x.js", "*", "ns"), ("./side.js", None, None)]
    assert js[3].is_star and js[3].alias == "ns" and js[4].imported_name is None             # side-effect import
    assert all(i.is_relative for i in js)
    static = {i.module: i for i in java if i.is_static}
    assert set(static) == {"java.lang.Math", "java.util.Collections"} and static["java.util.Collections"].is_star
    assert not next(i for i in java if i.module == "java.util").is_static


def test_import_candidates_are_exposed_but_never_treated_as_resolution(no_java_resolver, db, real, refs):
    with read_transaction(db):
        imports = service(db, real.alice, refs).list_file_imports("Main.java").data
    math = next(i for i in imports if i.module == "java.lang.Math")
    assert math.candidate_modules and math.resolved is False and math.resolution == "PENDING"


def test_import_pagination_and_errors(db, real, refs):
    with read_transaction(db):
        svc = service(db, real.alice, refs)
        first, second = svc.list_file_imports("mod.py", limit=5), svc.list_file_imports("mod.py", limit=5, offset=5)
        assert len(first.data) == 5 and first.page.has_more and len(second.data) == 4 and not second.page.has_more
        with pytest.raises(NotFound):
            svc.list_file_imports("missing.py")
        assert svc.list_file_imports("uni.py").data == []


# ------------------------------------------------------- name-only call-site search

def test_call_site_search_is_name_only_while_stored_resolution_follows_the_import(db, real, dup):
    with read_transaction(db):
        svc = service(db, real.alice, dup)
        env = svc.find_call_sites_by_name("helper")
        defs = [s for s in svc.search_symbols("helper", mode="exact").data]
    assert len(defs) == 2                                                                  # two real definitions share the name
    d = env.data
    assert d.name == "helper" and d.match_basis == "NAME_ONLY" and "not verified callers" in d.warning
    assert [(s.file_path, s.line, s.source_symbol) for s in d.sites] == [("c.py", 4, "use")]
    site = d.sites[0]
    # The search itself never resolves anything by name, but the stored resolution of that call site is right where a name
    # match would not be: c.py imports helper from a.py, so it is a.py's helper, not b.py's.
    assert site.resolved is True and site.resolution == "EXACT" and site.resolution_method == "import_from"
    a_helper = [s.symbol_id for s in defs if s.file_path == "a.py"][0]
    assert site.target_symbol_id == a_helper


def test_call_site_search_details(db, real, refs, dup):
    with read_transaction(db):
        svc = service(db, real.alice, refs)
        assert [(s.file_path, s.line) for s in svc.find_call_sites_by_name("helper").data.sites] == [("mod.py", 18)]
        assert svc.find_call_sites_by_name("HELPER").data.sites == []                      # case-sensitive
        assert svc.find_call_sites_by_name("never_called").data.sites == []
        assert [s.file_path for s in svc.find_call_sites_by_name("len", path_prefix="mod.py").data.sites] == []  # a file is not a dir
        assert svc.find_call_sites_by_name("foo").data.sites[0].file_path == "uni.py"
    with read_transaction(db):
        svc = service(db, real.alice, dup)
        assert [s.file_path for s in svc.find_call_sites_by_name("helper", path_prefix="c.py").data.sites] == []
        assert len(svc.find_call_sites_by_name("helper").data.sites) == 1


def test_call_site_pagination(db, real, tmp_path):
    many = "\n".join(f"def f{i}():\n    return shared()\n" for i in range(7))
    ing = ingest_repo(db, tmp_path, real.alice, {"many.py": many}, "many")
    with read_transaction(db):
        svc = service(db, real.alice, ing)
        pages, offset = [], 0
        while True:
            env = svc.find_call_sites_by_name("shared", limit=3, offset=offset)
            pages += [s.call_id for s in env.data.sites]
            if not env.page.has_more:
                break
            offset += 3
        whole = [s.call_id for s in svc.find_call_sites_by_name("shared", limit=200).data.sites]
    assert pages == whole and len(whole) == 7 and len(set(whole)) == 7


def test_call_site_input_validation(db, real, refs):
    with read_transaction(db):
        svc = service(db, real.alice, refs)
        for bad in ("", "   ", None, 5, "x" * 201, "a\x00b", "a\nb"):
            with pytest.raises(InvalidArgument):
                svc.find_call_sites_by_name(bad)
        with pytest.raises(InvalidArgument):
            svc.find_call_sites_by_name("a", path_prefix="../x")
        assert svc.find_call_sites_by_name("%").data.sites == []                          # no wildcard semantics
        assert svc.find_call_sites_by_name("_").data.sites == []


# ---------------------------------------------- `resolved` mirrors the database only

def set_resolution(db, call_id, **values):
    db.execute(update(FunctionCall).where(FunctionCall.call_id == uuid.UUID(call_id)).values(**values))
    db.commit()


EVIDENCE = {"v": 1, "method": "test", "steps": []}


def test_resolved_flag_reflects_stored_resolver_results_only(db, real, dup):
    with read_transaction(db):
        svc = service(db, real.alice, dup)
        site = svc.find_call_sites_by_name("helper").data.sites[0]
        target = sym(svc, "a.py", "helper")
    cases = [
        (dict(resolution="EXACT", target_symbol_id=uuid.UUID(target), resolution_method="import"), True),
        (dict(resolution="INFERRED", target_symbol_id=uuid.UUID(target), resolution_method="heuristic"), True),
        (dict(resolution="AMBIGUOUS", target_symbol_id=None, candidate_count=2), False),
        (dict(resolution="EXTERNAL", target_symbol_id=None), False),
        (dict(resolution="UNRESOLVED", target_symbol_id=None), False),
        (dict(resolution="PENDING", target_symbol_id=None, resolution_method=None), False),
    ]
    for values, expected in cases:
        evidence = None if values["resolution"] == "PENDING" else EVIDENCE
        set_resolution(db, site.call_id, **{"resolution_method": None, "candidate_count": None,
                                            "evidence": evidence, **values})
        with read_transaction(db):
            got = service(db, real.alice, dup).find_call_sites_by_name("helper").data.sites[0]
        assert got.resolved is expected, values
        assert (got.target_symbol_id == target) is expected, values                       # target only shown when resolved
        assert got.resolution == values["resolution"]


def test_database_rejects_a_link_that_contradicts_its_status(db, real, dup):
    """Since migration 0006 these states cannot be stored at all (they used to be only 'not shown as resolved')."""
    with read_transaction(db):
        svc = service(db, real.alice, dup)
        site = svc.find_call_sites_by_name("helper").data.sites[0]
        target = uuid.UUID(sym(svc, "a.py", "helper"))
    illegal = [
        dict(resolution="AMBIGUOUS", target_symbol_id=target, candidate_count=2, evidence=EVIDENCE),
        dict(resolution="EXTERNAL", target_symbol_id=target, evidence=EVIDENCE),
        dict(resolution="UNRESOLVED", target_symbol_id=target, evidence=EVIDENCE),
        dict(resolution="EXACT", target_symbol_id=None, evidence=EVIDENCE),               # claims exact, names no target
        dict(resolution="PENDING", target_symbol_id=target, evidence=None),               # stale target
        dict(resolution="EXACT", target_symbol_id=target, evidence=None),                 # a link without evidence
        dict(resolution="UNRESOLVED", target_symbol_id=None, evidence=None),              # a verdict without evidence
    ]
    for values in illegal:
        with pytest.raises(IntegrityError):
            set_resolution(db, site.call_id, **values)
        db.rollback()


def test_reader_never_shows_a_contradictory_row_as_resolved():
    """Defence in depth: the reader's own rule, for rows a future bug or a manual edit could produce."""
    from app.retrieval.queries.references import _is_resolved
    t = uuid.uuid4()
    assert _is_resolved("EXACT", t) and _is_resolved("INFERRED", t)
    assert not _is_resolved("EXACT", None)
    for status in ("AMBIGUOUS", "EXTERNAL", "UNRESOLVED", "PENDING"):
        assert not _is_resolved(status, t) and not _is_resolved(status, None)


# --------------------------------------------------------------- isolation and scoping

def test_calls_and_imports_are_isolated_between_repositories(db, real, refs, dup):
    with read_transaction(db):
        mine = service(db, real.alice, refs)
        other = service(db, real.bob, real.beta)
        assert other.find_call_sites_by_name("helper").data.sites == []
        mod_run = sym(mine, "mod.py", "run")
        with pytest.raises(NotFound):
            other.list_symbol_calls(mod_run)                                                # another repository's symbol
        with pytest.raises(NotFound):
            other.list_file_calls("mod.py")
        with pytest.raises(NotFound):
            other.list_file_imports("mod.py")


def test_pr_snapshot_calls_are_invisible_in_main(db, real, dup):
    main = db.scalar(sa_select(Snapshot).where(Snapshot.repo_id == dup.repo_id, Snapshot.kind == "MAIN"))
    pr = add_pr_snapshot(db, dup.repo, main)
    pr_file = add_file(db, pr, "c.py")
    db.add(FunctionCall(repo_id=dup.repo_id, source_file_id=pr_file.file_id, called_name="helper", arguments=[]))
    db.add(FunctionCall(repo_id=dup.repo_id, source_file_id=pr_file.file_id, called_name="pr_only_call", arguments=[]))
    db.commit()
    with read_transaction(db):
        svc = service(db, real.alice, dup)
        assert [s.file_path for s in svc.find_call_sites_by_name("helper").data.sites] == ["c.py"]
        assert len(svc.find_call_sites_by_name("helper").data.sites) == 1                  # only MAIN's own call
        assert svc.find_call_sites_by_name("pr_only_call").data.sites == []
        assert [c.called_name for c in svc.list_file_calls("c.py").data] == ["helper"]


# --------------------------------------------------------------------- query budget

def test_reference_query_counts_are_constant(db, engine, real, refs, tmp_path):
    body = "\n".join(f"def g{i}():\n    return helper(), other{i}()\n" for i in range(120))
    big = ingest_repo(db, tmp_path, real.alice, {"mod.py": R4_TREE["mod.py"], "big.py": body}, "bigref")

    def measure(ing):
        with read_transaction(db):
            svc = service(db, real.alice, ing)
            sid = sym(svc, "mod.py", "run")
            out = []
            for fn in (lambda: svc.list_symbol_calls(sid), lambda: svc.list_file_calls("mod.py"),
                       lambda: svc.list_file_imports("mod.py"), lambda: svc.find_call_sites_by_name("helper")):
                with StatementCounter(engine) as c:
                    fn()
                out.append(c.count)
        return tuple(out)

    small, large = measure(refs), measure(big)
    print(f"query counts (symbol calls, file calls, imports, call-sites): small {small}, large {large}")
    assert small == large and small[0] <= 2 and small[1] <= 2 and small[2] <= 2 and small[3] <= 2


# ---------------------------------------------------------------------------------- HTTP

def test_http_reference_endpoints(client, real, refs):
    sid = client.alice.get(url(refs, "symbols/search"), params={"q": "run", "mode": "exact"}).json()["data"][0]["symbol_id"]
    calls = client.alice.get(url(refs, f"symbols/{sid}/calls")).json()
    assert [c["called_name"] for c in calls["data"]] == ["other", "exit", "len", "helper"]
    assert set(calls["data"][0]) == {"reference_kind", "call_id", "called_name", "receiver", "callee_expr", "call_kind",
                                     "line", "column_byte", "arguments", "arg_count", "keyword_names", "flags",
                                     "source_symbol_id", "source_symbol", "file_path", "resolution", "resolved",
                                     "resolution_method", "target_symbol_id", "candidate_count", "parse"}
    assert calls["data"][0]["reference_kind"] == "RAW" and calls["data"][0]["resolved"] is False
    sites = client.alice.get(url(refs, "references/call-sites?name=helper")).json()["data"]
    assert sites["match_basis"] == "NAME_ONLY" and "not verified callers" in sites["warning"]
    assert [(s["file_path"], s["resolved"]) for s in sites["sites"]] == [("mod.py", False)]
    imports = client.alice.get(url(refs, "file/imports?path=mod.py")).json()["data"]
    assert imports[0]["module"] == "os" and imports[0]["reference_kind"] == "RAW"
    assert client.alice.get(url(refs, "file/calls?path=mod.py&limit=1")).json()["page"]["has_more"] is True


def test_http_reference_errors(client, real, refs):
    for tail in ("file/calls?path=mod.py", "file/imports?path=mod.py", "references/call-sites?name=x"):
        assert client.anon.get(url(refs, tail)).status_code == 401
        assert client.bob.get(url(refs, tail)).status_code == 404
    assert client.alice.get(url(refs, "references/call-sites")).status_code == 422
    assert client.alice.get(url(refs, "references/call-sites?name=")).status_code == 422
    assert client.alice.get(url(refs, "file/calls?path=../mod.py")).status_code == 422
    assert client.alice.get(url(refs, "file/calls?path=nope.py")).status_code == 404
    assert client.alice.get(url(refs, f"symbols/{uuid.uuid4()}/calls")).status_code == 404
    assert client.alice.get(url(refs, "symbols/bad-id/calls")).json()["code"] == "INVALID_ARGUMENT"
