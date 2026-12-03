"""R3: symbol outline, detail, lookup by name (with ambiguity) and bounded search."""
import uuid

import pytest
from sqlalchemy import select as sa_select

from app.retrieval import InvalidArgument, NotFound, limits, read_transaction
from database.models.snapshot import Snapshot
from tests.integration.retrieval.helpers import (StatementCounter, add_file, add_pr_snapshot, add_symbol,
                                                 ingest_repo, service, url)

SHAPES = '''
from typing import overload

class Shape:
    """Base shape."""
    def area(self):
        return 0

    class Meta:
        label = "x"


class Circle(Shape):
    def __init__(self, radius: float = 1.0, *args, **kw) -> None:
        self.radius = radius
        self.helper(radius)

    @property
    def diameter(self) -> float:
        return self.radius * 2

    @diameter.setter
    def diameter(self, v):
        self.radius = v / 2

    def area(self):
        return 3.14 * self.radius ** 2


if True:
    def compat():
        return 1
else:
    def compat():
        return 2


def ünï_fn(x):
    count = 0
    for i in range(x):
        count += i
    return count
'''
SYM_TREE = {
    "shapes.py": SHAPES,
    "tests/test_shapes.py": "def test_area():\n    assert True\n",
    "Greeter.java": "package demo;\nclass Greeter<T> {\n  <R> R convert(T t) { return null; }\n  void greet() { convert(null); }\n}\n",
}
BOB_TREE = {"shapes.py": "class Circle:\n    def area(self):\n        return 0\n"}


@pytest.fixture()
def syms(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, SYM_TREE, "syms")


@pytest.fixture()
def bobsyms(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.bob, BOB_TREE, "bobsyms")


def qn(items):
    return [i.qualified_name for i in items]


def sym_id(svc, path, qualified_name, index=0):
    return [s for s in svc.list_file_symbols(path).data.symbols if s.qualified_name == qualified_name][index].symbol_id


# ---------------------------------------------------------------------------- outline

def test_flat_outline_in_source_order(db, real, syms):
    with read_transaction(db):
        env = service(db, real.alice, syms).list_file_symbols("shapes.py")
    o = env.data
    assert o.path == "shapes.py" and o.parse.complete and o.truncated is False and o.tree is None
    assert qn(o.symbols) == ["Shape", "Shape.area", "Shape.Meta", "Circle", "Circle.__init__", "Circle.diameter",
                             "Circle.diameter", "Circle.area", "compat", "compat", "ünï_fn"]
    lines = [(s.type, s.start_line, s.end_line) for s in o.symbols]
    assert lines[0] == ("CLASS", 4, 10) and lines[1] == ("METHOD", 6, 7) and lines[-1] == ("FUNCTION", 38, 42)
    assert o.returned == 11 and env.snapshot.commit_sha == syms.head()
    by_q = {s.qualified_name: s for s in o.symbols}
    assert by_q["Shape.area"].parent_symbol_id == by_q["Shape"].symbol_id
    assert by_q["Shape"].parent_symbol_id is None and by_q["Shape.Meta"].type == "CLASS"
    assert all(s.file_path == "shapes.py" and s.language == "python" for s in o.symbols)


def test_nested_outline(db, real, syms):
    with read_transaction(db):
        o = service(db, real.alice, syms).list_file_symbols("shapes.py", tree=True).data
    assert o.symbols == []
    assert [(n.qualified_name, [c.qualified_name for c in n.children]) for n in o.tree] == [
        ("Shape", ["Shape.area", "Shape.Meta"]),
        ("Circle", ["Circle.__init__", "Circle.diameter", "Circle.diameter", "Circle.area"]),
        ("compat", []), ("compat", []), ("ünï_fn", [])]
    assert o.returned == 11                                                        # counts nodes, not roots


def test_outline_truncation_turns_orphans_into_roots(db, real, syms, monkeypatch):
    monkeypatch.setattr(limits, "OUTLINE_MAX_SYMBOLS", 3)
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        flat = svc.list_file_symbols("shapes.py").data
        tree = svc.list_file_symbols("shapes.py", tree=True).data
    assert flat.truncated is True and qn(flat.symbols) == ["Shape", "Shape.area", "Shape.Meta"]
    assert [n.qualified_name for n in tree.tree] == ["Shape"] and len(tree.tree[0].children) == 2


def test_outline_of_partial_failed_and_empty_files(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        partial = svc.list_file_symbols("legacy.py").data
        failed = svc.list_file_symbols("bad.py").data
    assert qn(partial.symbols) == ["old", "after_old"]
    assert partial.parse.status == "PARTIAL" and not partial.parse.complete
    assert all(s.parse.status == "PARTIAL" and "recovered" in s.parse.message for s in partial.symbols)
    assert failed.symbols == [] and failed.parse.status == "FAILED" and failed.returned == 0


def test_outline_misses_and_bad_paths(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        with pytest.raises(NotFound):
            svc.list_file_symbols("nope.py")
        for bad in ("", "../shapes.py", "/shapes.py", None):
            with pytest.raises(InvalidArgument):
                svc.list_file_symbols(bad)


# ----------------------------------------------------------------------------- detail

def test_class_detail(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        d = svc.get_symbol(sym_id(svc, "shapes.py", "Shape")).data
        circle = svc.get_symbol(sym_id(svc, "shapes.py", "Circle")).data
    assert (d.type, d.docstring, d.parent) == ("CLASS", "Base shape.", None)
    assert qn(d.children) == ["Shape.area", "Shape.Meta"] and d.children_truncated is False
    assert d.variables is None                                                      # not requested
    assert circle.metadata.base_classes == ["Shape"] and circle.metadata.interfaces == []


def test_method_detail(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        d = svc.get_symbol(sym_id(svc, "shapes.py", "Circle.__init__"), include={"children", "variables"}).data
    assert [(p.position, p.name, p.type, p.default, p.kind) for p in d.parameters] == [
        (0, "self", None, None, "POSITIONAL_OR_KEYWORD"), (1, "radius", "float", "1.0", "POSITIONAL_OR_KEYWORD"),
        (2, "args", None, None, "VAR_POSITIONAL"), (3, "kw", None, None, "VAR_KEYWORD")]
    assert d.return_type == "None" or d.return_type is None
    assert d.parent.qualified_name == "Circle" and d.parent.type == "CLASS"
    assert d.signature.startswith("def __init__(self, radius: float=1.0")      # the extractor's normalised form
    assert [(v.name, v.scope) for v in d.variables] == [("radius", "INSTANCE")] and d.variables_truncated is False
    assert d.raw_call_count == 1 and d.children == [] and d.definition_index == 0
    assert "constructor" in d.metadata.tags and d.complexity == 1
    assert d.start_line == 14 and d.end_line == 16 and d.is_test is False


def test_decorated_symbol_reports_both_start_lines(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        d = svc.get_symbol(sym_id(svc, "shapes.py", "Circle.diameter", 0)).data
    assert d.start_line == 19 and d.decorated_start_line == 18                       # decorator line precedes `def`
    assert d.return_type == "float" and "property" in d.metadata.tags


def test_language_specific_metadata(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        greeter = svc.get_symbol(sym_id(svc, "Greeter.java", "Greeter")).data
        convert = svc.get_symbol(sym_id(svc, "Greeter.java", "Greeter.convert")).data
    assert greeter.metadata.type_parameters == ["T"] and convert.metadata.type_parameters == ["R"]
    assert greeter.language == "java" and convert.parameters[0].name == "t" and convert.return_type == "R"


def test_detail_marks_symbols_from_partial_files(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        d = svc.get_symbol(sym_id(svc, "legacy.py", "after_old")).data
    assert d.parse.status == "PARTIAL" and d.parse.complete is False and "recovered" in d.parse.message


def test_detail_limits_are_reported(db, real, syms, monkeypatch):
    monkeypatch.setattr(limits, "DETAIL_MAX_CHILDREN", 1)
    monkeypatch.setattr(limits, "DETAIL_MAX_VARIABLES", 0)
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        shape = svc.get_symbol(sym_id(svc, "shapes.py", "Shape"), include={"children"}).data
        init = svc.get_symbol(sym_id(svc, "shapes.py", "Circle.__init__"), include={"variables"}).data
    assert len(shape.children) == 1 and shape.children_truncated is True
    assert init.variables == [] and init.variables_truncated is True


def test_detail_errors_and_isolation(db, real, syms, bobsyms):
    with read_transaction(db):
        alice, bob = service(db, real.alice, syms), service(db, real.bob, bobsyms)
        mine = sym_id(alice, "shapes.py", "Circle")
        theirs = sym_id(bob, "shapes.py", "Circle")
        assert mine != theirs
        with pytest.raises(NotFound):
            alice.get_symbol(theirs)                                                 # exists, but in another repository
        with pytest.raises(NotFound):
            alice.get_symbol(str(uuid.uuid4()))
        for bad in ("not-a-uuid", "", None, 5):
            with pytest.raises(InvalidArgument):
                alice.get_symbol(bad)
        for bad_include in ({"children", "nonsense"}, {"Children"}):
            with pytest.raises(InvalidArgument):
                alice.get_symbol(mine, include=bad_include)
        assert alice.get_symbol(mine).data.file_path == "shapes.py"


def test_pr_snapshot_symbols_are_invisible_in_main(db, real, syms):
    main = db.scalar(sa_select(Snapshot).where(Snapshot.repo_id == syms.repo_id, Snapshot.kind == "MAIN"))
    pr = add_pr_snapshot(db, syms.repo, main)
    f = add_file(db, pr, "shapes.py")
    pr_symbol = add_symbol(db, f, "Circle", symbol_type="CLASS")
    pr_only = add_symbol(db, add_file(db, pr, "pr_only.py"), "PrOnly", symbol_type="CLASS")
    db.commit()
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        for hidden in (pr_symbol.symbol_id, pr_only.symbol_id):
            with pytest.raises(NotFound):
                svc.get_symbol(str(hidden))
        assert qn(svc.list_file_symbols("shapes.py").data.symbols).count("Circle") == 1
        assert svc.search_symbols("PrOnly").data == []
        with pytest.raises(NotFound):
            svc.list_file_symbols("pr_only.py")
        assert [m.symbol_id for m in svc.get_symbol_by_name("shapes.py", "Circle").data.matches] != [str(pr_symbol.symbol_id)]


# ----------------------------------------------------------------------------- by name

def test_unique_name_is_not_ambiguous(db, real, syms):
    with read_transaction(db):
        r = service(db, real.alice, syms).get_symbol_by_name("shapes.py", "Circle.area").data
    assert r.ambiguous is False and len(r.matches) == 1
    m = r.matches[0]
    assert (m.definition_index, m.start_line, m.type) == (0, 26, "METHOD") and m.signature == "def area(self)"


def test_property_getter_and_setter_are_two_matches(db, real, syms):
    with read_transaction(db):
        r = service(db, real.alice, syms).get_symbol_by_name("shapes.py", "Circle.diameter").data
    assert r.ambiguous is True
    assert [(m.definition_index, m.start_line) for m in r.matches] == [(0, 19), (1, 23)]
    assert r.matches[0].symbol_id != r.matches[1].symbol_id
    assert r.matches[0].signature != r.matches[1].signature
    assert r.matches[0].body_hash != r.matches[1].body_hash


def test_conditional_redefinitions_are_ambiguous(db, real, syms):
    with read_transaction(db):
        r = service(db, real.alice, syms).get_symbol_by_name("shapes.py", "compat").data
    assert r.ambiguous is True and [(m.definition_index, m.start_line) for m in r.matches] == [(0, 31), (1, 34)]


def test_disambiguation_by_line_or_definition_index(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        by_line = svc.get_symbol_by_name("shapes.py", "compat", line=34).data
        by_index = svc.get_symbol_by_name("shapes.py", "compat", definition_index=0).data
        both = svc.get_symbol_by_name("shapes.py", "compat", line=31, definition_index=0).data
        with pytest.raises(NotFound):
            svc.get_symbol_by_name("shapes.py", "compat", line=99)
        with pytest.raises(NotFound):
            svc.get_symbol_by_name("shapes.py", "compat", line=31, definition_index=1)       # contradictory
    assert [m.start_line for m in by_line.matches] == [34] and by_line.ambiguous is True   # still says it was ambiguous
    assert [m.start_line for m in by_index.matches] == [31] and [m.start_line for m in both.matches] == [31]


def test_by_name_misses_and_bad_input(db, real, syms, bobsyms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        for path, name in (("shapes.py", "Nope"), ("missing.py", "Circle"), ("shapes.py", "circle"),
                           ("tests/test_shapes.py", "Circle")):
            with pytest.raises(NotFound):
                svc.get_symbol_by_name(path, name)
        for kwargs in (dict(path="../x", qualified_name="a"), dict(path="shapes.py", qualified_name=""),
                       dict(path="shapes.py", qualified_name="x" * 501), dict(path="shapes.py", qualified_name=5),
                       dict(path="shapes.py", qualified_name="Circle", line=-1),
                       dict(path="shapes.py", qualified_name="Circle", line="3"),
                       dict(path="shapes.py", qualified_name="Circle", definition_index=True)):
            with pytest.raises(InvalidArgument):
                svc.get_symbol_by_name(**kwargs)
        bob = service(db, real.bob, bobsyms).get_symbol_by_name("shapes.py", "Circle").data
    assert bob.matches[0].file_path == "shapes.py" and bob.matches[0].start_line == 1     # bob's own Circle


# ----------------------------------------------------------------------------- search

def test_auto_search_ranks_exact_then_prefix_then_substring(db, real, syms):
    with read_transaction(db):
        env = service(db, real.alice, syms).search_symbols("area")
    assert qn(env.data) == ["Circle.area", "Shape.area", "test_area"]                  # exact name x2, then substring
    assert env.data[2].file_path == "tests/test_shapes.py" and env.data[2].is_test is True
    assert env.page.has_more is False and env.snapshot.commit_sha == syms.head()


def test_search_modes(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        assert qn(svc.search_symbols("Circle.area", mode="exact").data) == ["Circle.area"]
        assert svc.search_symbols("circle.area", mode="exact").data == []                  # exact is case-sensitive
        assert qn(svc.search_symbols("are", mode="prefix").data) == ["Circle.area", "Shape.area"]
        assert qn(svc.search_symbols("ARE", mode="prefix").data) == ["Circle.area", "Shape.area"]   # prefix ignores case
        assert qn(svc.search_symbols("rea", mode="substring").data) == ["Circle.area", "Shape.area", "test_area"]
        assert qn(svc.search_symbols("Circl", mode="fuzzy").data)[0] == "Circle"
        assert qn(svc.search_symbols("diameter", mode="text").data) == ["Circle.diameter", "Circle.diameter"]
        assert qn(svc.search_symbols("shape", mode="text").data)[:1] == ["Shape"]          # docstring is searchable
        assert svc.search_symbols("zzzzzz").data == []


def test_search_unicode_and_qualified_names(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        assert qn(svc.search_symbols("ünï").data) == ["ünï_fn"]
        assert qn(svc.search_symbols("circle.").data) == ["Circle.__init__", "Circle.area", "Circle.diameter", "Circle.diameter"]
        assert qn(svc.search_symbols("Shape.Meta", mode="exact").data) == ["Shape.Meta"]


def test_search_filters(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        assert qn(svc.search_symbols("area", symbol_type="method").data) == ["Circle.area", "Shape.area"]
        assert qn(svc.search_symbols("area", symbol_type="FUNCTION").data) == ["test_area"]
        assert qn(svc.search_symbols("area", is_test=False).data) == ["Circle.area", "Shape.area"]
        assert qn(svc.search_symbols("area", is_test=True).data) == ["test_area"]
        assert qn(svc.search_symbols("area", path_prefix="tests").data) == ["test_area"]
        assert svc.search_symbols("greet", language="java").data[0].qualified_name == "Greeter.greet"
        assert svc.search_symbols("greet", language="python").data == []
        assert qn(svc.search_symbols("greet", symbol_type="CLASS").data) == ["Greeter"]      # substring of the class name
        assert svc.search_symbols("greet", symbol_type="INTERFACE").data == []


def test_like_wildcards_in_search_are_literal(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        assert svc.search_symbols("%").data == []
        assert sorted(qn(svc.search_symbols("_", mode="substring").data)) == sorted(
            ["Circle.__init__", "test_area", "ünï_fn"])
        assert qn(svc.search_symbols("_fn", mode="substring").data) == ["ünï_fn"]
        assert svc.search_symbols("c_rcle", mode="substring").data == []               # '_' is not "any character"


def test_search_pagination_is_consistent_and_bounded(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        everything = qn(svc.search_symbols("a", limit=200).data)
        collected, offset = [], 0
        while True:
            env = svc.search_symbols("a", limit=3, offset=offset)
            collected += qn(env.data)
            if not env.page.has_more:
                break
            offset += 3
        again = qn(svc.search_symbols("a", limit=200).data)
    assert collected == everything == again and len(everything) >= 6
    assert svc.search_symbols("a", limit=1000).page.limit == limits.MAX_PAGE_SIZE


def test_search_rejects_unsafe_or_expensive_input(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        bad = [dict(q=""), dict(q="   "), dict(q=None), dict(q=5), dict(q="x" * 101), dict(q="a\x00b"), dict(q="a\nb"),
               dict(q="ab", mode="fuzzy"), dict(q="abc", mode="nonsense"), dict(q="area", symbol_type="FUNC TION"),
               dict(q="area", symbol_type="x" * 31), dict(q="area", symbol_type=5), dict(q="area", language=""),
               dict(q="area", is_test="yes"), dict(q="area", path_prefix="../x"), dict(q="area", limit=0),
               dict(q="area", offset=-1), dict(q="area", offset=limits.MAX_OFFSET + 1)]
        for kwargs in bad:
            with pytest.raises(InvalidArgument):
                svc.search_symbols(**kwargs)


def test_fuzzy_search_is_capped(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        with pytest.raises(InvalidArgument):
            svc.search_symbols("Circle", mode="fuzzy", limit=200, offset=limits.FUZZY_CANDIDATE_CAP)
        assert svc.search_symbols("Circle", mode="fuzzy", limit=200, offset=limits.FUZZY_CANDIDATE_CAP - 200).data == []
        env = svc.search_symbols("Circle", mode="fuzzy", limit=1)
        assert qn(env.data) == ["Circle"] and env.page.total is None


def test_fuzzy_threshold_filters_distant_names(db, real, syms):
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        assert svc.search_symbols("aera", mode="fuzzy").data == []                      # shares too few trigrams
        close = qn(svc.search_symbols("Circel", mode="fuzzy").data)
    assert "Circle" in close


def test_fuzzy_threshold_setting_is_applied(db, real, syms, monkeypatch):
    # PostgreSQL's own default is 0.3, so only a different configured value proves the setting is used.
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        monkeypatch.setattr(limits, "FUZZY_SIMILARITY_THRESHOLD", 0.95)
        assert svc.search_symbols("Circel", mode="fuzzy").data == []                    # too strict to match
    with read_transaction(db):
        svc = service(db, real.alice, syms)
        monkeypatch.setattr(limits, "FUZZY_SIMILARITY_THRESHOLD", 0.05)
        assert "area" in [s.name for s in svc.search_symbols("aera", mode="fuzzy").data]   # lenient enough to match


def test_metadata_keeps_tags_and_decorators_apart(db, real, tmp_path):
    src = ("import functools\n\n@registry.register('x')\ndef plain():\n    return 1\n\n"
           "@functools.cache\ndef cached():\n    return 1\n")
    deco = ingest_repo(db, tmp_path, real.alice, {"deco.py": src}, "deco")
    with read_transaction(db):
        svc = service(db, real.alice, deco)
        plain = svc.get_symbol(sym_id(svc, "deco.py", "plain")).data.metadata
        cached = svc.get_symbol(sym_id(svc, "deco.py", "cached")).data.metadata
    assert plain.decorators == ["registry.register('x')"] and plain.tags == []        # a decorator is not a tag
    assert cached.decorators == ["functools.cache"] and cached.tags == ["cached"]     # the tag is the normalised form


def test_search_results_carry_parse_quality(db, real):
    with read_transaction(db):
        hit = service(db, real.alice, real.alpha).search_symbols("after_old").data[0]
    assert hit.file_path == "legacy.py" and hit.parse.status == "PARTIAL" and not hit.parse.complete


def test_search_is_isolated_between_repositories(db, real, syms, bobsyms):
    with read_transaction(db):
        mine = service(db, real.alice, syms).search_symbols("Circle", mode="exact").data
        bobs = service(db, real.bob, bobsyms).search_symbols("Circle", mode="exact").data
        only_bobs = service(db, real.bob, bobsyms).search_symbols("diameter").data
    assert [m.start_line for m in mine] == [13] and [m.start_line for m in bobs] == [1]
    assert only_bobs == []                                                               # alice's `diameter` is invisible


# ------------------------------------------------------------------------- query budget

def test_symbol_query_counts_are_constant(db, engine, real, syms, tmp_path):
    big_tree = {"big.py": "\n".join(f"def f{i}(a, b):\n    return g{i}(a)\n" for i in range(150))}
    big_tree["shapes.py"] = SHAPES
    big = ingest_repo(db, tmp_path, real.alice, big_tree, "bigsym")

    def measure(ing):
        with read_transaction(db):
            svc = service(db, real.alice, ing)
            sid = svc.search_symbols("Circle.__init__", mode="exact").data[0].symbol_id
            out = []
            for fn in (lambda: svc.search_symbols("a"), lambda: svc.search_symbols("Circl", mode="fuzzy"),
                       lambda: svc.list_file_symbols("shapes.py"),
                       lambda: svc.get_symbol(sid, include={"children", "variables"}),
                       lambda: svc.get_symbol_by_name("shapes.py", "compat")):
                with StatementCounter(engine) as c:
                    fn()
                out.append(c.count)
        return tuple(out)

    small, large = measure(syms), measure(big)
    print(f"query counts (search, fuzzy, outline, detail, by-name): small {small}, large {large}")
    assert small == large
    assert small[0] <= 1 and small[1] <= 3 and small[2] <= 2 and small[3] <= 5 and small[4] <= 1


# -------------------------------------------------------------------------------- HTTP

def test_http_symbol_endpoints(client, real, syms):
    r = client.alice.get(url(syms, "symbols/search?q=area&mode=prefix&limit=1"))
    assert r.status_code == 200
    body = r.json()
    assert body["page"]["has_more"] is True and body["data"][0]["qualified_name"] == "Circle.area"
    assert set(body["data"][0]) == {"symbol_id", "name", "qualified_name", "type", "file_path", "language", "start_line",
                                    "end_line", "visibility", "is_test", "parent_symbol_id", "parse"}
    sid = body["data"][0]["symbol_id"]
    detail = client.alice.get(url(syms, f"symbols/{sid}?include=children,variables")).json()["data"]
    assert detail["qualified_name"] == "Circle.area" and detail["children"] == [] and detail["variables"] == []
    by_name = client.alice.get(url(syms, "symbols/by-name"), params={"path": "shapes.py", "qualified_name": "compat"})
    assert by_name.status_code == 200 and by_name.json()["data"]["ambiguous"] is True       # not captured by {symbol_id}
    outline = client.alice.get(url(syms, "file/symbols?path=shapes.py&tree=true")).json()["data"]
    assert outline["tree"][0]["qualified_name"] == "Shape" and outline["symbols"] == []


def test_http_symbol_errors_and_isolation(client, real, syms):
    assert client.anon.get(url(syms, "symbols/search?q=a")).status_code == 401
    assert client.bob.get(url(syms, "symbols/search?q=a")).json()["code"] == "NOT_FOUND"
    assert client.alice.get(url(syms, "symbols/search")).status_code == 422                 # q is required
    assert client.alice.get(url(syms, "symbols/search?q=ab&mode=fuzzy")).json()["code"] == "INVALID_ARGUMENT"
    assert client.alice.get(url(syms, "symbols/not-a-uuid")).json()["code"] == "INVALID_ARGUMENT"
    assert client.alice.get(url(syms, f"symbols/{uuid.uuid4()}")).status_code == 404
    assert client.alice.get(url(syms, f"symbols/{uuid.uuid4()}?include=bogus")).status_code in (404, 422)
    assert client.alice.get(url(syms, "file/symbols?path=missing.py")).status_code == 404
    assert client.alice.get(url(syms, "symbols/by-name"), params={"path": "shapes.py", "qualified_name": "Nope"}).status_code == 404
