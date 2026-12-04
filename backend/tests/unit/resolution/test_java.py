"""Java resolution (doc 15): type names, overloads, members, imports, hierarchy. Pure: no database."""
from __future__ import annotations

import json

import pytest

from app.resolution.java.expr import parse as parse_expr
from app.resolution.java.resolver import JavaResolver
from app.resolution.java.typeref import parse_type
from tests.unit.resolution.helpers_js import javaworld


def at(w, r):
    s = w.view.symbols.get(r.target_symbol_id)
    return None if s is None else (s.qualified_name, s.start_line)


# ---------------------------------------------------------------------------- reading text

@pytest.mark.parametrize("text, kind, name, dims", [
    ("Repo", "NAME", "Repo", 0), ("java.util.List<String>", "NAME", "java.util.List", 0), ("Repo[]", "NAME", "Repo", 1),
    ("Repo...", "NAME", "Repo", 1), ("int", "PRIMITIVE", "int", 0), ("int[][]", "PRIMITIVE", "int", 2), ("var", "VAR", None, 0),
    ("final Repo", "NAME", "Repo", 0), ("@NonNull Repo", "NAME", "Repo", 0), ("Map<String, List<Repo>>", "NAME", "Map", 0),
    ("? extends Repo", "NONE", None, 0), ("", "NONE", None, 0),
])
def test_type_text(text, kind, name, dims):
    t = parse_type(text)
    assert (t.kind, t.name, t.dims) == (kind, name, dims)


def test_expression_shapes():
    steps = parse_expr('foo(1, "a,b").bar[2].baz()')
    assert [(s.kind, s.text) for s in steps] == [("call", "foo"), ("field", "bar"), ("index", "2"), ("call", "baz")]
    assert steps[0].nargs == 2                                            # a comma inside a string is not an argument separator
    assert [s.kind for s in parse_expr("((Repo) o)")] == ["paren"]
    assert parse_expr("a ? b : c") is None and parse_expr("x + 1") is None


# ---------------------------------------------------------------------------- type names

def test_type_name_lookup_order(tmp_path):
    w = javaworld(tmp_path, {
        "a/Util.java": "package a;\npublic class Util { public static void m() {} }\n",
        "b/Util.java": "package b;\npublic class Util { public static void m() {} }\n",
        "c/Util.java": "package c;\npublic class Util { public static void m() {} }\n",
        "c/Main.java": ("package c;\nimport a.*;\nimport b.*;\nimport java.util.*;\npublic class Main {\n  class Inner { static void m() {} }\n"
                        "  void t() { Util.m(); Inner.m(); }\n}\n"),
        "d/Main.java": "package d;\nimport a.Util;\nimport b.*;\npublic class Main { void t() { Util.m(); } }\n",
        "e/Main.java": "package e;\nimport a.*;\nimport b.*;\npublic class Main { void t() { Util.m(); } }\n",
    })
    r = w.call("c/Main.java", "Util.m")
    assert (r.status, w.sym(r)) == ("EXACT", ("c/Util.java", "Util.m"))            # same package beats on-demand imports
    assert w.sym(w.call("c/Main.java", "Inner.m")) == ("c/Main.java", "Main.Inner.m")   # a member type beats everything
    assert w.sym(w.call("d/Main.java", "Util.m")) == ("a/Util.java", "Util.m")     # a single-type import beats on-demand
    amb = w.call("e/Main.java", "Util.m")
    assert (amb.status, amb.reason) == ("AMBIGUOUS", "multiple_providers") and len(amb.candidates) == 2   # two on-demand providers


def test_java_lang_is_implicit_unless_the_repository_declares_the_name(tmp_path):
    w = javaworld(tmp_path, {
        "p/Math.java": "package p;\npublic class Math { public static int abs(int x) { return x; } }\n",
        "p/Use.java": "package p;\npublic class Use { void t() { Math.abs(1); String.valueOf(1); System.out.println(2); } }\n",
        "q/Use.java": "package q;\npublic class Use { void t() { Math.abs(1); } }\n",
    })
    assert w.sym(w.call("p/Use.java", "Math.abs")) == ("p/Math.java", "Math.abs")
    q = w.call("q/Use.java", "Math.abs")
    assert (q.status, q.evidence["external"]["qualname"]) == ("EXTERNAL", "java.lang.Math.abs")
    assert w.call("p/Use.java", "String.valueOf").evidence["external"]["origin"] == "stdlib"
    assert w.call("p/Use.java", "System.out.println").evidence["external"]["qualname"] == "java.io.PrintStream.println"


# ---------------------------------------------------------------------------- overloads

def test_overload_selection_follows_the_compiler_phases(tmp_path):
    w = javaworld(tmp_path, {"p/O.java": (
        "package p;\nclass O {\n"
        "  static void f(int a) {}\n  static void f(long a) {}\n  static void f(Object a) {}\n  static void f(String a) {}\n"
        "  static void h(Integer a) {}\n  static void h(double a) {}\n"
        "  static void v(int... a) {}\n  static void v(String s, int... a) {}\n"
        "  void t(int i, long l, Object o, String s, short sh) {\n"
        "    f(i); f(l); f(o); f(s); f(null); f(sh); h(1); v(); v(1, 2); v(\"x\", 3);\n  }\n}\n")})
    expected = {"f": [("f", 3), ("f", 4), ("f", 5), ("f", 6), ("f", 6), ("f", 3)], "h": [("h", 8)]}
    calls = sorted((c for c in w.view.calls.values()), key=lambda c: (c.line, c.extra.get("column", 0)))
    got = [(c.called_name, at(w, w.call_results[c.call_id])) for c in calls]
    assert got == [("f", ("O.f", 3)), ("f", ("O.f", 4)), ("f", ("O.f", 5)), ("f", ("O.f", 6)), ("f", ("O.f", 6)),
                   ("f", ("O.f", 3)), ("h", ("O.h", 8)), ("v", ("O.v", 9)), ("v", ("O.v", 9)), ("v", ("O.v", 10))]


def test_unknown_argument_types_leave_a_finite_ambiguity_not_a_guess(tmp_path):
    w = javaworld(tmp_path, {"p/O.java": (
        "package p;\nclass O {\n  static void f(int a) {}\n  static void f(String a) {}\n  static void f(int a, int b) {}\n"
        "  void t(java.util.List<String> xs) { xs.forEach(x -> f(x)); }\n}\n")})
    r = w.call("p/O.java", "f")
    assert (r.status, r.reason) == ("AMBIGUOUS", "overloaded") and len(r.candidates) == 2        # the two one-argument overloads


def test_an_overload_narrowed_by_partially_known_arguments_is_inferred(tmp_path):
    w = javaworld(tmp_path, {"p/O.java": (
        "package p;\nclass O {\n  static void f(int a, String b) {}\n  static void f(String a, String b) {}\n"
        "  void t(java.util.List<String> xs) { xs.forEach(x -> f(x, \"s\")); xs.forEach(x -> f(1, x)); }\n}\n")})
    r = w.call("p/O.java", "f", line=5, nth=1)
    assert (r.status, at(w, r)) == ("INFERRED", ("O.f", 3)) and "overload_by_partial_types" in r.evidence["caveats"]


# ---------------------------------------------------------------------------- members and visibility

def test_private_members_are_not_inherited_but_an_outer_class_shares_them(tmp_path):
    w = javaworld(tmp_path, {"p/V.java": (
        "package p;\nclass A { private void s() {} protected void p() {} }\nclass B extends A { void t() { s(); p(); this.s(); } }\n"
        "class Out { private void h() {} class In { void t() { h(); } } }\n")})
    assert w.call("p/V.java", "s").reason == "name_not_found"
    assert w.call("p/V.java", "this.s").reason == "member_not_found"
    assert w.sym(w.call("p/V.java", "p")) == ("p/V.java", "A.p")
    assert w.sym(w.call("p/V.java", "h")) == ("p/V.java", "Out.h")


def test_the_innermost_class_with_a_member_of_that_name_decides(tmp_path):
    w = javaworld(tmp_path, {"p/S.java": (
        "package p;\nclass S {\n  void f() {}\n  void f(int x) {}\n  class In {\n    void f() {}\n    void g() { f(); }\n    void h() { f(1); }\n  }\n}\n")})
    assert at(w, w.call("p/S.java", "f", line=7)) == ("S.In.f", 6)
    assert w.call("p/S.java", "f", line=8).reason == "unsupported_construct"       # In has an f, none takes an int


def test_local_classes_are_found_and_anonymous_class_bodies_are_not_trusted(tmp_path):
    w = javaworld(tmp_path, {"p/L.java": (
        "package p;\nclass L {\n  void h() {}\n  void t() {\n    class Loc { void m() {} }\n    new Loc().m();\n"
        "    Runnable r = new Runnable() { public void run() { h(); } };\n  }\n}\n")})
    assert w.sym(w.call("p/L.java", "new Loc().m")) == ("p/L.java", "L.t.Loc.m")
    assert w.call("p/L.java", "h").reason == "unsupported_construct"               # the anonymous class could declare its own h


def test_a_variable_obscures_a_type_and_a_lambda_parameter_hides_a_field(tmp_path):
    w = javaworld(tmp_path, {"p/X.java": (
        "package p;\nclass Other { void go() {} static class Util { static void ping() {} } }\nclass Repo { void save() {} }\n"
        "class X {\n  Other Util;\n  Repo repo;\n  void t(java.util.List<Repo> xs) {\n    Util.go();\n    xs.forEach(repo -> repo.save());\n    repo.save();\n  }\n}\n")})
    assert w.sym(w.call("p/X.java", "Util.go")) == ("p/X.java", "Other.go")
    assert w.call("p/X.java", "repo.save", line=9).reason == "untyped_receiver"    # the lambda parameter, not the field
    assert w.sym(w.call("p/X.java", "repo.save", line=10)) == ("p/X.java", "Repo.save")


def test_listed_jdk_supertypes_do_not_hide_the_repository_but_unlisted_ones_do(tmp_path):
    w = javaworld(tmp_path, {"p/E.java": (
        "package p;\nclass E1 extends Exception { void t() { getMessage(); nope(); } }\n"
        "class E2 extends java.util.ArrayList<String> { void t() { size(); } }\n"
        "class E3 extends org.lib.Base { void t() { inherited(); } }\n")})
    assert w.call("p/E.java", "getMessage").evidence["external"]["qualname"] == "java.lang.Exception.getMessage"
    assert w.call("p/E.java", "nope").reason == "name_not_found"
    assert w.call("p/E.java", "size").reason == "external_base"
    assert w.call("p/E.java", "inherited").reason == "external_base"


# ---------------------------------------------------------------------------- imports

def test_imports(tmp_path):
    w = javaworld(tmp_path, {
        "a/C.java": "package a;\npublic class C { public static void s(int x) {} public static void s(String x) {} public static final int K = 1; public static void one() {} public static class N {} }\n",
        "m/M.java": ("package m;\nimport a.C;\nimport a.C.N;\nimport a.*;\nimport a.Missing;\nimport b.Missing2;\nimport static a.C.s;\nimport static a.C.one;\n"
                     "import static a.C.K;\nimport static a.C.*;\nimport static java.lang.Math.*;\nimport java.util.*;\npublic class M {}\n"),
    })
    st = lambda mod, name=None: w.imp("m/M.java", mod, name)                  # noqa: E731
    assert w.sym(st("a", "C")) == ("a/C.java", "C")
    assert w.sym(st("a.C", "N")) == ("a/C.java", "C.N")
    assert (st("a", "*").status, st("a", "*").reason) == ("UNRESOLVED", "package_wildcard")
    assert (st("a", "Missing").status, st("a", "Missing").reason) == ("UNRESOLVED", "member_not_found")
    assert st("b", "Missing2").status == "EXTERNAL" and st("b", "Missing2").evidence["external"]["origin"] == "third_party"
    amb = st("a.C", "s")
    assert (amb.status, amb.reason) == ("AMBIGUOUS", "overloaded")
    assert w.sym(st("a.C", "one")) == ("a/C.java", "C.one")
    k = st("a.C", "K")
    assert k.status == "EXACT" and k.target_symbol_id is None and k.target_file_id is not None
    assert w.sym(st("a.C", "*")) == ("a/C.java", "C")
    assert st("java.lang.Math", "*").status == "EXTERNAL" and st("java.util", "*").evidence["external"]["origin"] == "stdlib"


# ---------------------------------------------------------------------------- hierarchy

def test_hierarchy_relations_and_overrides(tmp_path):
    w = javaworld(tmp_path, {"p/H.java": (
        "package p;\ninterface I { void a(); void b(int x); }\ninterface J extends I {}\nabstract class A implements J { public void a() {} private void p() {} static void s() {} }\n"
        "class B extends A implements Runnable { public void a() {} public void b(int x) {} public void b(String x) {} private void p() {} static void s() {} public void run() {} }\n")})
    rel = {(w.qn(b.class_symbol_id)[1], b.index, b.relation, b.resolution.status) for b in w.hierarchy.bases}
    assert rel == {("J", 0, "INHERITS", "EXACT"), ("A", 0, "IMPLEMENTS", "EXACT"), ("B", 0, "INHERITS", "EXACT"), ("B", 1, "IMPLEMENTS", "EXTERNAL")}
    assert w.overrides() == {("A.a", "I.a"), ("B.a", "A.a"), ("B.b", "I.b")}          # not private, not static, same signature only


# ---------------------------------------------------------------------------- partial files, determinism, contract

def test_links_into_and_out_of_a_partial_file_are_inferred_and_evidence_is_stable(tmp_path):
    files = {"p/Ok.java": "package p;\npublic class Ok { public void fine() {} }\n",
             "p/Bad.java": "package p;\npublic class Bad {\n  public void good() {}\n  public void bad( { }\n}\n",
             "p/U.java": "package p;\nclass U { void t(Ok o, Bad b) { o.fine(); b.good(); } }\n"}
    w = javaworld(tmp_path, files)
    assert w.facts.files["p/Bad.java"] == "PARTIAL"
    assert w.call("p/U.java", "o.fine").status == "EXACT" and w.call("p/U.java", "b.good").status == "INFERRED"
    r = w.call("p/U.java", "o.fine")
    assert len(json.dumps(r.evidence, separators=(",", ":"))) <= 2048
    assert javaworld(tmp_path / "again", files).call("p/U.java", "o.fine").evidence == r.evidence


def test_a_subset_of_files_resolves_exactly_as_the_whole(tmp_path):
    w = javaworld(tmp_path, {
        "a/A.java": "package a;\npublic class A { public void m() {} public static A make() { return new A(); } }\n",
        "b/B.java": "package b;\nimport a.A;\npublic class B { void t(A a) { a.m(); A.make().m(); } }\n"})
    full = w.resolver.resolve_calls()
    part = JavaResolver(w.view).resolve_calls({w.view.files_by_path["b/B.java"].file_id})
    assert {k: (v.status, v.target_symbol_id) for k, v in part.items()} == {k: (full[k].status, full[k].target_symbol_id) for k in part}


def test_the_resolver_declares_what_it_handles():
    assert JavaResolver.languages == ("java",) and JavaResolver.name == "java"
    assert JavaResolver.handles_calls and JavaResolver.handles_hierarchy


# ---------------------------------------------------------------------------- found by mutation testing

def test_a_private_field_is_not_inherited_but_a_nested_class_shares_its_outer_classes_fields(tmp_path):
    w = javaworld(tmp_path, {"p/A.java": (
        "package p;\nclass Helper { void go() {} }\nclass A { private Helper h; protected Helper q; }\n"
        "class B extends A { void t() { h.go(); q.go(); } }\nclass Out { private Helper k; class In { void t() { k.go(); } } }\n")})
    assert w.call("p/A.java", "h.go").reason == "name_not_found"
    assert w.sym(w.call("p/A.java", "q.go")) == ("p/A.java", "Helper.go")
    assert w.sym(w.call("p/A.java", "k.go")) == ("p/A.java", "Helper.go")


def test_a_fixed_arity_method_beats_a_variable_arity_one(tmp_path):
    w = javaworld(tmp_path, {"p/V.java": "package p;\nclass V { static void v(int... a) {}\n static void v(int a, int b) {}\n void t() { v(1, 2); v(1); } }\n"})
    assert at(w, w.call("p/V.java", "v", nth=0)) == ("V.v", 3)
    assert at(w, w.call("p/V.java", "v", nth=1)) == ("V.v", 2)


def test_external_wildcard_imports(tmp_path):
    one = javaworld(tmp_path / "one", {"p/W.java": "package p;\nimport x.*;\nclass W { void t() { Foo.bar(); } }\n"})
    r = one.call("p/W.java", "Foo.bar")
    assert (r.status, r.evidence["external"]["qualname"], r.evidence["caveats"]) == ("EXTERNAL", "x.Foo.bar", ["wildcard_import_assumed"])
    two = javaworld(tmp_path / "two", {"p/W.java": "package p;\nimport x.*;\nimport y.*;\nclass W { void t() { Foo.bar(); } }\n"})
    assert (two.call("p/W.java", "Foo.bar").status, two.call("p/W.java", "Foo.bar").reason) == ("UNRESOLVED", "wildcard_unknown")


def test_argument_conversions(tmp_path):
    w = javaworld(tmp_path, {"p/W.java": "package p;\nclass W { static void f(String s) {}\n static void g(Object o) {}\n void t(Object o) { f(o); g(1); } }\n"})
    assert w.call("p/W.java", "f").status == "UNRESOLVED"              # an Object is not a String
    assert (w.call("p/W.java", "g").status, w.call("p/W.java", "g").evidence["method"]) == ("EXACT", "implicit_this")   # int boxes to Integer, an Object


def test_this_inside_an_anonymous_class_is_not_trusted(tmp_path):
    w = javaworld(tmp_path, {"p/W.java": "package p;\nclass W { void a() {}\n void t() { Runnable r = new Runnable() { void b() {} public void run() { this.b(); this.a(); } }; } }\n"})
    assert w.call("p/W.java", "this.b").reason == "unsupported_construct" and w.call("p/W.java", "this.a").reason == "unsupported_construct"


def test_a_typed_receiver_with_an_outside_supertype_names_the_reason(tmp_path):
    w = javaworld(tmp_path, {"p/W.java": "package p;\nclass E3 extends org.lib.Base { }\nclass U { void t(E3 e) { e.inherited(); } }\n"})
    assert w.call("p/W.java", "e.inherited").reason == "external_base"


def test_a_call_from_a_static_method_is_labelled_as_one(tmp_path):
    w = javaworld(tmp_path, {"p/A.java": "package p;\nclass A { static void s() { t(); } static void t() {} void u() { t(); } }\n"})
    assert w.call("p/A.java", "t", nth=0).evidence["method"] == "static_call"
    assert w.call("p/A.java", "t", nth=1).evidence["method"] == "implicit_this"


def test_an_override_in_a_partial_file_is_inferred(tmp_path):
    w = javaworld(tmp_path, {"p/A.java": "package p;\nclass A { void m() {} }\n",
                             "p/B.java": "package p;\nclass B extends A {\n void m() {}\n void bad( { }\n}\n"})
    edge = next(e for e in w.hierarchy.overrides)
    assert (edge.status, edge.evidence["caveats"]) == ("INFERRED", ["partial_file"])


def test_a_static_import_that_finds_nothing_says_why(tmp_path):
    w = javaworld(tmp_path, {"a/C.java": "package a;\npublic class C extends org.lib.Base { }\n",
                             "a/D.java": "package a;\npublic class D { }\n",
                             "m/M.java": "package m;\nimport static a.C.nope;\nimport static a.D.nope;\nclass M {}\n"})
    assert w.imp("m/M.java", "a.C", "nope").reason == "external_base"
    assert w.imp("m/M.java", "a.D", "nope").reason == "member_not_found"


def test_arrays_convert_only_to_arrays_and_to_object(tmp_path):
    w = javaworld(tmp_path, {"p/W.java": "package p;\nclass W { static void f(int[] a) {}\n static void g(Object o) {}\n void t(int[] arr) { f(1); g(arr); f(arr); } }\n"})
    assert w.call("p/W.java", "f", nth=0).status == "UNRESOLVED"      # an int is not an int[]
    assert w.call("p/W.java", "g").status == "EXACT" and w.call("p/W.java", "f", nth=1).status == "EXACT"


def test_a_type_variable_as_constructor_or_supertype_never_becomes_a_reason_code(tmp_path):
    w = javaworld(tmp_path, {"p/G.java": "package p;\nclass G<T> { T make() { return new T(); } }\nclass H<T> extends T { }\n"})
    assert w.call("p/G.java", "T").status == "UNRESOLVED"            # used to raise: the type variable's name was taken as the reason


def test_locals_of_initializer_blocks_type_their_receivers(tmp_path):
    """Found by the Tier B dev split: locals of `static {}` and instance initializer blocks were not recorded."""
    w = javaworld(tmp_path, {"p/A.java": ("package p;\nimport java.util.*;\nclass B { void go() {} }\nclass A {\n  static final Set<String> S;\n"
                                          "  static { final Set<String> xs = new HashSet<>(); xs.add(\"a\"); B b = new B(); b.go(); S = xs; }\n"
                                          "  { List<String> ys = new ArrayList<>(); ys.add(\"b\"); }\n}\n")})
    assert w.call("p/A.java", "xs.add").evidence["external"]["qualname"] == "java.util.Set.add"
    assert w.sym(w.call("p/A.java", "b.go")) == ("p/A.java", "B.go")
    assert w.call("p/A.java", "ys.add").evidence["external"]["qualname"] == "java.util.List.add"
