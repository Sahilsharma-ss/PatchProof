"""TypeScript resolution (doc 12): module resolution, spaces, declared types, interfaces, namespaces. Pure: no database."""
from __future__ import annotations

import uuid

import pytest

from app.resolution.layer import LayerView
from app.resolution.typescript.annotations import parse_type
from app.resolution.typescript.modules import TsModuleIndex
from app.resolution.typescript.resolver import TypeScriptResolver
from tests.unit.resolution.helpers_js import tsworld


def sym(w, r):
    return w.sym(r)


# ---------------------------------------------------------------------------- annotations

@pytest.mark.parametrize("text, kind, name", [
    ("Repo", "NAME", "Repo"), ("ns.Repo", "NAME", "ns.Repo"), ("Repo<string>", "NAME", "Repo"), ("Repo | null", "NAME", "Repo"),
    ("undefined | Repo", "NAME", "Repo"), ("readonly Repo", "NAME", "Repo"), ("(Repo)", "NAME", "Repo"),
    ("A | B", "UNION", None), ("string", "NONE", None), ("any", "NONE", None), ("Repo[]", "NONE", None),
    ("A & B", "NONE", None), ("typeof x", "NONE", None), ("{ a: number }", "NONE", None), ("() => void", "NONE", None),
    ("[A, B]", "NONE", None), ("", "NONE", None), (None, "NONE", None), ("null", "NONE", None),
])
def test_type_annotations_are_read_conservatively(text, kind, name):
    t = parse_type(text)
    assert (t.kind, t.name) == (kind, name)


# ---------------------------------------------------------------------------- module resolution

def find(paths, spec, importer="app/main.ts"):
    files = [{"file_id": uuid.uuid4(), "file_path": p, "language": "typescript", "parse_status": "PARSED"} for p in sorted(set(paths) | {importer})]
    v = LayerView.from_rows(uuid.uuid4(), uuid.uuid4(), "typescript", files=files)
    look = TsModuleIndex(v).find(spec, v.files_by_path[importer])
    return look.kind, (look.file.path if look.file else None), look.reason or look.origin


def test_the_compiler_order_decides_and_a_js_extension_names_the_ts_file():
    files = ["app/a.ts", "app/a.tsx", "app/a.d.ts", "app/b.tsx", "app/c.d.ts", "app/d/index.tsx", "app/e.mts", "app/f.cts"]
    assert find(files, "./a") == ("FILE", "app/a.ts", None)                      # .ts before .tsx before .d.ts: not ambiguous
    assert find(files, "./a.js") == ("FILE", "app/a.ts", None)
    assert find(files, "./b") == ("FILE", "app/b.tsx", None)
    assert find(files, "./b.jsx") == ("FILE", "app/b.tsx", None)
    assert find(files, "./c") == ("FILE", "app/c.d.ts", None)
    assert find(files, "./d") == ("FILE", "app/d/index.tsx", None)
    assert find(files, "./e.mjs") == ("FILE", "app/e.mts", None)
    assert find(files, "./f.cjs") == ("FILE", "app/f.cts", None)
    assert find(files, "./a.ts") == ("FILE", "app/a.ts", None)
    assert find(files, "./nope.js") == ("MISSING", None, "module_not_found")
    assert find(files, "./x.css") == ("MISSING", None, "asset_module")
    assert find(files, "@/a") == ("MISSING", None, "alias_unsupported")
    assert find(files, "react") == ("EXTERNAL", None, "third_party")


# ---------------------------------------------------------------------------- types

def test_declared_parameter_variable_and_attribute_types_give_inferred_links(tmp_path):
    w = tsworld(tmp_path, {
        "lib.ts": "export class R { save() {} }\nexport interface I { put(): void }\n",
        "m.ts": ("import { R, I } from './lib.js';\n"
                 "class S {\n  private r: R;\n  constructor(private i: I, public o?: R) {}\n"
                 "  go(p: R, q: I, n: R | null, u: R | undefined) { p.save(); q.put(); n.save(); u.save(); this.r.save(); this.i.put(); this.o?.save(); }\n}\n"
                 "function f() { const v: R = make(); v.save(); }\nfunction make(): R { return new R(); }\n"),
    })
    for expr, target in (("p.save", ("lib.ts", "R.save")), ("q.put", ("lib.ts", "I.put")), ("n.save", ("lib.ts", "R.save")),
                         ("u.save", ("lib.ts", "R.save")), ("this.r.save", ("lib.ts", "R.save")), ("this.i.put", ("lib.ts", "I.put")),
                         ("this.o?.save", ("lib.ts", "R.save")), ("v.save", ("lib.ts", "R.save"))):
        r = w.call("m.ts", expr)
        assert (r.status, sym(w, r)) == ("INFERRED", target), expr
        assert "declared_type" in r.evidence["caveats"]


def test_a_type_parameter_a_union_of_unknowns_or_a_library_type_gives_no_type(tmp_path):
    w = tsworld(tmp_path, {
        "lib.ts": "export class R { save() {} }\n",
        "m.ts": ("import { R } from './lib.js';\n"
                 "function g<R>(x: R) { x.save(); }\nfunction h<T extends R>(x: T) { x.save(); }\n"
                 "function i(x: R | Date, y: R[], z: any, k: unknown, s: string) { x.save(); y.save(); z.save(); k.save(); s.save(); }\n"),
    })
    for line in (2, 3):
        assert w.call("m.ts", "x.save", line=line).reason == "untyped_receiver"
    r = w.call("m.ts", "x.save", line=4)
    assert (r.status, r.reason) == ("UNRESOLVED", "union_type")
    for e in ("y.save", "z.save", "k.save", "s.save"):
        assert w.call("m.ts", e).reason == "untyped_receiver", e


def test_a_union_with_the_member_in_every_alternative_is_ambiguous_or_one_inherited_definition(tmp_path):
    w = tsworld(tmp_path, {"m.ts": (
        "class A { go() {} }\nclass B { go() {} }\nclass Base { run() {} }\nclass C extends Base {}\nclass D extends Base {}\n"
        "function f(x: A | B, y: C | D, z: A | C) { x.go(); y.run(); z.go(); }\n")})
    amb = w.call("m.ts", "x.go")
    assert amb.status == "AMBIGUOUS" and sorted(c[1] for c in w.cands(amb)) == ["A.go", "B.go"]
    one = w.call("m.ts", "y.run")
    assert (one.status, sym(w, one)) == ("INFERRED", ("m.ts", "Base.run"))
    assert w.call("m.ts", "z.go").reason == "union_type"                          # C has no go: nothing is proven


def test_types_and_values_live_in_different_spaces(tmp_path):
    w = tsworld(tmp_path, {
        "lib.ts": "export class R { save() {} }\nexport interface T { run(): void }\n",
        "m.ts": ("import { R } from './lib.js';\nimport type { T } from './lib.js';\n"
                 "interface Dup { a(): void }\nfunction Dup() {}\n"
                 "function f(t: T) { const T = { run() {} }; t.run(); Dup(); }\n"
                 "function g(R: any) { R.save(); }\n"),
    })
    assert sym(w, w.call("m.ts", "t.run")) == ("lib.ts", "T.run")                  # the const T is not a type
    assert sym(w, w.call("m.ts", "Dup")) == ("m.ts", "Dup")                        # the interface does not make the call ambiguous
    assert w.call("m.ts", "R.save").reason == "untyped_receiver"                   # a parameter named R is not the class


def test_overload_signatures_and_their_implementation_are_one_declaration(tmp_path):
    w = tsworld(tmp_path, {"m.ts": (
        "function over(a: string): string;\nfunction over(a: number): number;\nfunction over(a: any): any { return a; }\n"
        "class B { put(a: string): void;\n put(a: number): void;\n put(a: any): void {} }\n"
        "function f() { over('a'); new B().put(1); }\n")})
    r = w.call("m.ts", "over")
    assert (r.status, sym(w, r)) == ("EXACT", ("m.ts", "over")) and w.view.symbols[r.target_symbol_id].start_line == 3
    p = w.call("m.ts", "new B().put")
    assert (p.status, sym(w, p)) == ("EXACT", ("m.ts", "B.put")) and w.view.symbols[p.target_symbol_id].start_line == 6


def test_return_annotations_casts_and_non_null_assertions(tmp_path):
    w = tsworld(tmp_path, {"m.ts": (
        "class R { save() {} load(): R { return this; } }\nfunction make(): R { return new R(); }\nfunction other() { return new R(); }\n"
        "function f(a: any, b?: R) { make().save(); make().load().save(); other().save(); (a as R).save(); (a as Unknown).save(); b!.save(); }\n")})
    assert sym(w, w.call("m.ts", "make().save")) == ("m.ts", "R.save")
    assert sym(w, w.call("m.ts", "make().load().save")) == ("m.ts", "R.save")
    assert w.call("m.ts", "other().save").reason == "untyped_receiver"            # no return annotation
    assert sym(w, w.call("m.ts", "(a as R).save")) == ("m.ts", "R.save")
    assert w.call("m.ts", "(a as Unknown).save").reason == "untyped_receiver"
    assert sym(w, w.call("m.ts", "b!.save")) == ("m.ts", "R.save")


def test_namespaces_enums_and_ambient_declarations(tmp_path):
    w = tsworld(tmp_path, {
        "lib.ts": "export namespace N { export function f() {} export namespace Deep { export function g() {} } }\nexport enum E { A }\n",
        "decl.d.ts": "export declare function amb(x: number): void;\n",
        "m.ts": "import { N, E } from './lib.js';\nimport { amb } from './decl.js';\nfunction r() { N.f(); N.Deep.g(); N.nope(); E.A.toString(); amb(1); }\n",
    })
    assert sym(w, w.call("m.ts", "N.f")) == ("lib.ts", "N.f")
    assert sym(w, w.call("m.ts", "N.Deep.g")) == ("lib.ts", "N.Deep.g")
    assert w.call("m.ts", "N.nope").reason == "member_not_found"
    assert w.call("m.ts", "E.A.toString").reason == "untyped_receiver"
    assert sym(w, w.call("m.ts", "amb")) == ("decl.d.ts", "amb")


def test_interfaces_extends_and_implements_are_hierarchy_edges_and_dispatch_is_inferred(tmp_path):
    w = tsworld(tmp_path, {"m.ts": (
        "interface A { a(): void }\ninterface B extends A { b(): void }\nclass C implements A, B { a() {} b() {} }\n"
        "abstract class Base { abstract go(): void }\nclass D extends Base { go() {} }\n"
        "function f(b: B, c: C) { b.a(); c.a(); }\n")})
    relations = {(w.qn(b.class_symbol_id)[1], b.index, b.relation, b.resolution.status) for b in w.hierarchy.bases}
    assert ("B", 0, "INHERITS", "EXACT") in relations and ("C", 0, "IMPLEMENTS", "EXACT") in relations and ("C", 1, "IMPLEMENTS", "EXACT") in relations
    assert ("D", 0, "INHERITS", "EXACT") in relations
    assert w.overrides() == {("D.go", "Base.go")}
    r = w.call("m.ts", "b.a")
    assert (r.status, sym(w, r)) == ("INFERRED", ("m.ts", "A.a")) and "interface_dispatch" in r.evidence["caveats"]
    assert sym(w, w.call("m.ts", "c.a")) == ("m.ts", "C.a")


def test_the_resolver_declares_what_it_handles_and_leaves_javascript_alone():
    assert TypeScriptResolver.languages == ("typescript",) and TypeScriptResolver.name == "typescript"
    assert TypeScriptResolver.handles_calls and TypeScriptResolver.handles_hierarchy
    from app.resolution.javascript.resolver import JavaScriptResolver
    assert JavaScriptResolver.languages == ("javascript",)


def test_a_type_only_import_does_not_clash_with_a_local_value_of_the_same_name(tmp_path):
    w = tsworld(tmp_path, {
        "lib.ts": "export interface Dup { a: number }\n",
        "m.ts": "import type { Dup } from './lib.js';\nfunction Dup() {}\nfunction f(x: Dup) { Dup(); }\n",
    })
    r = w.call("m.ts", "Dup")
    assert (r.status, sym(w, r)) == ("EXACT", ("m.ts", "Dup"))


def test_an_attribute_declared_with_different_types_along_the_chain_is_not_typed(tmp_path):
    w = tsworld(tmp_path, {"m.ts": (
        "class R1 { go() {} }\nclass R2 { go() {} }\nclass A { x: R1; }\nclass B extends A { x: R2; run() { this.x.go(); } }\n"
        "class C { y: R1; z: R1; run() { this.y.go(); } }\nclass D extends C { y: R1; run2() { this.y.go(); } }\n")})
    assert w.call("m.ts", "this.x.go").reason == "union_type"
    assert w.call("m.ts", "this.y.go", line=6).status == "INFERRED"                        # the same type everywhere: typed


def test_namespace_members_collapse_overloads_but_not_real_duplicates(tmp_path):
    w = tsworld(tmp_path, {"m.ts": (
        "namespace N { export function o(a: string): void; export function o(a: number): void; export function o(a: any): void {}\n"
        "  export function twice() {} export function twice() {} }\nfunction f() { N.o(1); N.twice(); }\n")})
    r = w.call("m.ts", "N.o")
    assert (r.status, sym(w, r)) == ("EXACT", ("m.ts", "N.o")) and w.view.symbols[r.target_symbol_id].start_line == 1
    assert w.call("m.ts", "N.twice").reason == "rebound"
