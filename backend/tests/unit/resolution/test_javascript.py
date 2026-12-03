"""JavaScript resolution (doc 10): modules, exports, scopes, calls, classes. Pure: no database."""
from __future__ import annotations

import json
import uuid

import pytest

from app.resolution.javascript.modules import ModuleIndex
from app.resolution.javascript.resolver import JavaScriptResolver
from app.resolution.layer import LayerView
from tests.unit.resolution.helpers_js import jsworld


def sym(w, r):
    return w.sym(r)


# ---------------------------------------------------------------------------- module specifiers

def view_of(paths: list[str]) -> LayerView:
    files = [{"file_id": uuid.uuid4(), "file_path": p, "language": "javascript", "parse_status": "PARSED"} for p in paths]
    return LayerView.from_rows(uuid.uuid4(), uuid.uuid4(), "javascript", files=files)


def find(paths, spec, importer="app/main.js"):
    v = view_of(sorted(set(paths) | {importer}))
    look = ModuleIndex(v).find(spec, v.files_by_path[importer])
    return look.kind, (look.file.path if look.file else None), look.reason or look.origin


def test_relative_specifiers_follow_the_file_then_directory_algorithm():
    files = ["app/util.js", "app/lib/index.js", "app/x.mjs", "app/data.js/index.js", "lib/top.js"]
    assert find(files, "./util") == ("FILE", "app/util.js", None)
    assert find(files, "./util.js") == ("FILE", "app/util.js", None)
    assert find(files, "./lib") == ("FILE", "app/lib/index.js", None)
    assert find(files, "./lib/") == ("FILE", "app/lib/index.js", None)
    assert find(files, "./x") == ("FILE", "app/x.mjs", None)
    assert find(files, "../lib/top") == ("FILE", "lib/top.js", None)
    assert find(files, "./data.js") == ("FILE", "app/data.js/index.js", None) or find(files, "./data.js")[0] == "MISSING"
    assert find(files, "../../outside") == ("MISSING", None, "module_not_found")
    assert find(files, "./nope") == ("MISSING", None, "module_not_found")


def test_a_file_beats_a_directory_of_the_same_name_and_several_extensions_are_ambiguous():
    assert find(["app/a.js", "app/a/index.js"], "./a") == ("FILE", "app/a.js", None)
    kind, _, _ = find(["app/a.js", "app/a.jsx"], "./a")
    assert kind == "AMBIGUOUS"
    kind, _, _ = find(["app/a/index.js", "app/a/index.mjs"], "./a")
    assert kind == "AMBIGUOUS"


def test_bare_specifiers_are_external_unless_they_could_name_the_repository():
    files = ["src/util.js", "components/Button.js"]
    assert find(files, "react") == ("EXTERNAL", None, "third_party")
    assert find(files, "@scope/pkg/sub") == ("EXTERNAL", None, "third_party")
    assert find(files, "fs") == ("EXTERNAL", None, "stdlib")
    assert find(files, "node:test") == ("EXTERNAL", None, "stdlib")
    assert find(files, "fs/promises") == ("EXTERNAL", None, "stdlib")
    assert find(files, "src/util") == ("MISSING", None, "module_not_found")            # may be a baseUrl import
    assert find(files, "components/Button") == ("MISSING", None, "module_not_found")
    assert find(files, "@/util") == ("MISSING", None, "alias_unsupported")
    assert find(files, "#internal") == ("MISSING", None, "alias_unsupported")
    assert find(files, "./styles.css") == ("MISSING", None, "asset_module")
    assert find(files, "./data.json") == ("MISSING", None, "asset_module")


def test_a_package_name_that_shadows_a_node_core_module_is_still_node_core():
    assert find(["fs/index.js"], "fs") == ("EXTERNAL", None, "stdlib")                  # node core wins over a directory `fs`


# ---------------------------------------------------------------------------- exports

def test_an_explicit_export_beats_export_star_and_two_stars_providing_one_name_are_ambiguous(tmp_path):
    w = jsworld(tmp_path, {
        "a.js": "export function f() {}\nexport function g() {}\n",
        "b.js": "export function f() {}\nexport function h() {}\n",
        "both.js": "export * from './a.js';\nexport * from './b.js';\nexport function f() {}\n",
        "two.js": "export * from './a.js';\nexport * from './b.js';\n",
        "use.js": "import { f, g, h } from './both.js';\nimport { f as f2 } from './two.js';\n",
    })
    assert sym(w, w.imp("use.js", "./both.js", "f")) == ("both.js", "f")                # explicit wins
    assert sym(w, w.imp("use.js", "./both.js", "g")) == ("a.js", "g")
    assert sym(w, w.imp("use.js", "./both.js", "h")) == ("b.js", "h")
    amb = w.imp("use.js", "./two.js", "f")
    assert amb.status == "AMBIGUOUS" and amb.reason == "multiple_providers"
    assert w.cands(amb) == [("a.js", "f", 1), ("b.js", "f", 1)]


def test_a_star_export_from_an_unknown_source_is_never_read_as_the_name_not_existing(tmp_path):
    w = jsworld(tmp_path, {
        "barrel.js": "export * from 'some-package';\nexport function own() {}\n",
        "use.js": "import { own, other } from './barrel.js';\n",
    })
    assert sym(w, w.imp("use.js", "./barrel.js", "own")) == ("barrel.js", "own")
    r = w.imp("use.js", "./barrel.js", "other")
    assert (r.status, r.reason) == ("UNRESOLVED", "wildcard_unknown")


def test_opaque_commonjs_exports_are_not_a_proof_of_absence(tmp_path):
    w = jsworld(tmp_path, {
        "o.js": "const base = {};\nmodule.exports = { ...base, known() {} };\n",
        "use.js": "import { known, unknown } from './o.js';\n",
    })
    assert sym(w, w.imp("use.js", "./o.js", "known")) == ("o.js", "default.known")
    assert w.imp("use.js", "./o.js", "unknown").reason == "opaque_exports"


def test_exports_whose_value_is_defined_by_the_export_itself_are_values_of_the_module_not_missing(tmp_path):
    w = jsworld(tmp_path, {
        "syms.js": "module.exports = { kA: Symbol('a'), kB: 1 };\n",
        "assigned.js": "module.exports.isClean = Symbol('c');\nexports.other = 2;\n",
        "dflt.js": "import { make } from './x.js';\nexport default make();\n",
        "x.js": "export function make() {}\n",
        "use.js": ("import { kA } from './syms.js';\nimport { isClean } from './assigned.js';\nimport d from './dflt.js';\n"
                   "import { nope } from './syms.js';\nfunction r() { kA(); isClean(); d(); }\n"),
    })
    for mod, name in (("./syms.js", "kA"), ("./assigned.js", "isClean"), ("./dflt.js", "default")):
        r = w.imp("use.js", mod, name)
        assert r.status == "EXACT" and r.target_file_id is not None and r.target_symbol_id is None, (mod, name)
    assert w.imp("use.js", "./syms.js", "nope").reason == "opaque_exports" or w.imp("use.js", "./syms.js", "nope").reason == "member_not_found"
    assert w.imp("use.js", "./syms.js", "nope").status == "UNRESOLVED"
    assert w.call("use.js", "kA").reason == "callable_value"                          # a value, not a function we can name


def test_commonjs_default_interop_module_exports_value_versus_module_object(tmp_path):
    w = jsworld(tmp_path, {
        "fn.js": "function make() {}\nmodule.exports = make;\n",
        "obj.js": "function a() {}\nmodule.exports = { a };\n",
        "use.js": "const m = require('./fn');\nconst o = require('./obj');\nimport d from './fn.js';\nimport e from './obj.js';\n",
    })
    assert sym(w, w.imp("use.js", "./fn")) == ("fn.js", "make")                          # require(fn) IS the function
    assert w.imp("use.js", "./obj").target_file_id is not None and w.imp("use.js", "./obj").target_symbol_id is None
    assert sym(w, w.imp("use.js", "./fn.js", "default")) == ("fn.js", "make")
    e = w.imp("use.js", "./obj.js", "default")                                           # default import of a CJS object: the module
    assert e.target_file_id is not None and e.target_symbol_id is None


def test_re_export_chains_are_followed_but_a_chain_beyond_the_depth_limit_is_not_guessed(tmp_path):
    files = {"m0.js": "export function f() {}\n"}
    for i in range(1, 12):
        files[f"m{i}.js"] = f"export {{ f }} from './m{i - 1}.js';\n"
    files["use.js"] = "import { f as a } from './m3.js';\nimport { f as b } from './m11.js';\n"
    w = jsworld(tmp_path, files)
    assert sym(w, w.imp("use.js", "./m3.js", "f")) == ("m0.js", "f")
    far = w.imp("use.js", "./m11.js", "f")
    assert (far.status, far.reason) == ("UNRESOLVED", "import_unresolved")


def test_resolution_is_a_pure_function_of_the_facts_whatever_the_order_or_subset(tmp_path):
    w = jsworld(tmp_path, {
        "a.js": "export { f } from './b.js';\nexport * from './c.js';\n",
        "b.js": "export { f } from './a.js';\nexport function g() {}\n",
        "c.js": "export function h() {}\nexport * from './a.js';\n",
        "use.js": "import { f, g, h } from './a.js';\nfunction r() { f(); g(); h(); }\n",
    })
    full = w.resolver.resolve_imports()
    for fid in w.view.files:
        subset = JavaScriptResolver(w.view).resolve_imports({fid})
        for k, res in subset.items():
            assert (res.status, res.reason, res.target_symbol_id, res.target_file_id) == \
                   (full[k].status, full[k].reason, full[k].target_symbol_id, full[k].target_file_id)
    calls_full = w.resolver.resolve_calls()
    calls_one = JavaScriptResolver(w.view).resolve_calls({w.view.files_by_path["use.js"].file_id})
    assert {k: (v.status, v.reason) for k, v in calls_one.items()} == {k: (calls_full[k].status, calls_full[k].reason) for k in calls_one}


# ---------------------------------------------------------------------------- scopes and calls

def test_a_parameter_or_callback_parameter_hides_an_import_of_the_same_name(tmp_path):
    w = jsworld(tmp_path, {
        "lib.js": "export function helper() {}\n",
        "m.js": ("import { helper } from './lib.js';\n"
                 "function a(helper) { helper(); }\n"
                 "function b(xs) { xs.forEach((helper) => helper()); }\n"
                 "function c(xs) { xs.forEach(function (helper) { helper(); }); }\n"
                 "function d(xs) { xs.forEach(({ helper }) => helper()); }\n"
                 "function e(xs) { try { go(); } catch (helper) { helper(); } }\n"
                 "function f() { const { helper } = {}; helper(); }\n"
                 "function g() { helper(); }\n"),
    })
    for line in range(2, 8):
        r = w.call("m.js", "helper", line=line)
        assert (r.status, r.reason) in {("UNRESOLVED", "callable_value"), ("UNRESOLVED", "rebound")}, line
    assert sym(w, w.call("m.js", "helper", line=8)) == ("lib.js", "helper")


def test_a_destructured_or_loop_parameter_hides_the_import_too(tmp_path):
    w = jsworld(tmp_path, {
        "lib.js": "export function helper() {}\n",
        "m.js": ("import { helper } from './lib.js';\n"
                 "function h({ helper }) { helper(); }\n"
                 "function i([helper]) { helper(); }\n"
                 "function j(a, { x: { helper } }) { helper(); }\n"
                 "class C { p({ helper }) { helper(); } }\n"),
    })
    for line in range(2, 6):
        assert w.call("m.js", "helper", line=line).reason == "callable_value", line


def test_a_value_derived_from_new_is_not_an_instance(tmp_path):
    w = jsworld(tmp_path, {"m.js": ("class R { save() {} make() {} }\n"
                                    "function f() { const a = new R(); const b = new R().make; a.save(); b.save(); new R().make.call(1); }\n")})
    assert w.call("m.js", "a.save").status == "INFERRED"
    assert w.call("m.js", "b.save").reason == "untyped_receiver"


def test_a_name_used_before_a_conditional_function_definition_is_ambiguous_between_the_definitions(tmp_path):
    w = jsworld(tmp_path, {"m.js": "if (x) { function p() {} } else { function p() {} }\np();\n"})
    r = w.call("m.js", "p")
    assert r.status == "AMBIGUOUS" and r.reason == "conditional_definitions" and len(r.candidates) == 2


def test_this_follows_javascript_binding_rules(tmp_path):
    w = jsworld(tmp_path, {"m.js": (
        "class K {\n"
        "  a() {}\n"
        "  static s() {}\n"
        "  direct() { this.a(); }\n"
        "  viaArrow() { [1].forEach(() => this.a()); const f = () => this.a(); f(); }\n"
        "  viaFunction() { [1].forEach(function () { this.a(); }); }\n"
        "  static st() { this.s(); this.a(); }\n"
        "}\n"
        "function free() { this.a(); }\n")})
    assert sym(w, w.call("m.js", "this.a", line=4)) == ("m.js", "K.a")
    assert w.call("m.js", "this.a", line=4).status == "INFERRED"                          # `this` may be a subclass instance
    assert sym(w, w.call("m.js", "this.a", line=5, nth=0)) == ("m.js", "K.a")             # arrow keeps `this`
    assert w.call("m.js", "this.a", line=6).reason == "untyped_receiver"                  # function expression rebinds `this`
    assert sym(w, w.call("m.js", "this.s", line=7)) == ("m.js", "K.s")                    # static method: this is the class
    assert w.call("m.js", "this.a", line=7).reason == "member_not_found"                  # no STATIC a
    assert w.call("m.js", "this.a", line=9).reason == "untyped_receiver"                  # no enclosing class


def test_super_looks_in_the_parent_chain_and_stops_at_an_unknown_base(tmp_path):
    w = jsworld(tmp_path, {"m.js": (
        "class A { m() {} static s() {} }\n"
        "class B extends A { m() { super.m(); } static s() { super.s(); } n() { super.zzz(); } }\n"
        "class C extends Unknown { m() { super.m(); } }\n"
        "class D extends A { constructor() { super(); } }\n")})
    ok = w.call("m.js", "super.m", line=2)
    assert (ok.status, sym(w, ok)) == ("EXACT", ("m.js", "A.m"))
    assert sym(w, w.call("m.js", "super.s", line=2)) == ("m.js", "A.s")
    assert w.call("m.js", "super.zzz", line=2).reason == "member_not_found"
    assert w.call("m.js", "super.m", line=3).reason == "mro_incomplete"
    assert sym(w, w.call("m.js", "super", line=4)) == ("m.js", "A")


def test_overrides_are_found_inside_the_proven_chain_only(tmp_path):
    w = jsworld(tmp_path, {"m.js": (
        "class A { run() {} stop() {} static make() {} get p() { return 1; } constructor() {} }\n"
        "class B extends A { run() {} static make() {} get p() { return 2; } constructor() { super(); } extra() {} }\n"
        "class C extends B { run() {} stop() {} }\n"
        "class X extends Unknown { run() {} }\n"
        "class Y extends X { run() {} }\n")})
    assert w.overrides() == {("B.run", "A.run"), ("B.make", "A.make"), ("C.run", "B.run"), ("C.stop", "A.stop"), ("Y.run", "X.run")}
    assert w.chain("m.js", "C") == (["C", "B", "A"], "COMPLETE")
    assert w.chain("m.js", "Y")[1] == "UNKNOWN"
    assert all(o.status == "EXACT" for o in w.hierarchy.overrides)


def test_instance_attribute_types_need_every_assignment_to_agree(tmp_path):
    w = jsworld(tmp_path, {"m.js": (
        "class R { save() {} }\nclass L { info() {} }\n"
        "class S {\n"
        "  constructor() { this.r = new R(); this.l = new L(); this.l = new R(); this.q = make(); }\n"
        "  go() { this.r.save(); this.l.save(); this.q.x(); }\n"
        "}\n"
        "function make() {}\n")})
    r = w.call("m.js", "this.r.save")
    assert (r.status, sym(w, r)) == ("INFERRED", ("m.js", "R.save"))
    assert w.call("m.js", "this.l.save").reason == "untyped_receiver"                   # assigned two different classes
    assert w.call("m.js", "this.q.x").reason == "untyped_receiver"


def test_private_methods_are_class_members(tmp_path):
    w = jsworld(tmp_path, {"m.js": "class K {\n  #p() {}\n  go() { this.#p(); this.#q(); }\n}\n"})
    r = w.call("m.js", "this.#p")
    assert (r.status, sym(w, r)) == ("INFERRED", ("m.js", "K.#p"))
    assert w.call("m.js", "this.#q").reason == "member_not_found"


def test_a_method_and_an_instance_property_of_the_same_name_are_not_resolved(tmp_path):
    w = jsworld(tmp_path, {"m.js": "class K { constructor() { this.h = () => 1; } h() {} go() { this.h(); } }\n"})
    assert w.call("m.js", "this.h").reason == "rebound"


def test_calls_of_a_class_and_new_link_the_class_and_static_members_are_not_instance_members(tmp_path):
    w = jsworld(tmp_path, {"m.js": (
        "class K { m() {} static s() {} }\n"
        "function use() { K.s(); K.m(); new K(); const k = new K(); k.m(); k.s(); }\n")})
    assert sym(w, w.call("m.js", "K.s")) == ("m.js", "K.s")
    assert w.call("m.js", "K.m").reason == "member_not_found"
    assert sym(w, w.call("m.js", "K")) == ("m.js", "K")
    assert sym(w, w.call("m.js", "k.m")) == ("m.js", "K.m")
    assert w.call("m.js", "k.s").reason == "member_not_found"


def test_const_aliases_are_followed_but_let_bindings_and_cycles_are_not(tmp_path):
    w = jsworld(tmp_path, {"m.js": (
        "function f() {}\n"
        "const a = f;\nconst b = a;\nlet c = f;\nconst x = y;\nconst y = x;\n"
        "function use() { a(); b(); c(); x(); }\n")})
    assert sym(w, w.call("m.js", "a")) == ("m.js", "f") and sym(w, w.call("m.js", "b")) == ("m.js", "f")
    assert w.call("m.js", "c").reason == "callable_value"
    assert w.call("m.js", "x").reason == "callable_value"


def test_global_names_are_external_only_when_nothing_declares_them(tmp_path):
    w = jsworld(tmp_path, {"m.js": (
        "function parseInt() {}\n"
        "function a() { parseInt(); console.log(); undeclared(); }\n"
        "function b(console) { console.log(); }\n")})
    assert sym(w, w.call("m.js", "parseInt")) == ("m.js", "parseInt")                      # declared: not the global
    assert w.call("m.js", "console.log", line=2).status == "EXTERNAL"
    assert w.call("m.js", "undeclared").reason == "name_not_found"
    assert w.call("m.js", "console.log", line=3).reason == "untyped_receiver"              # a parameter hides the global


def test_a_partially_parsed_file_never_proves_a_negative_and_caps_links_at_inferred(tmp_path):
    w = jsworld(tmp_path, {
        "ok.js": "export function f() {}\n",
        "pc.js": "import { f } from './ok.js';\nfunction a() { f(); console.log(); gone(); }\nconst x = ;\n",
    })
    assert w.facts.files["pc.js"] == "PARTIAL"
    assert w.call("pc.js", "f").status == "INFERRED"
    assert w.call("pc.js", "console.log").reason == "partial_file"
    assert w.call("pc.js", "gone").reason == "partial_file"
    assert "partial_file" in w.call("pc.js", "f").evidence["caveats"]


# ---------------------------------------------------------------------------- evidence and framework contract

def test_evidence_is_small_deterministic_and_names_the_files_it_consulted(tmp_path):
    files = {"a.js": "export function f() {}\n", "b.js": "export { f } from './a.js';\n",
             "use.js": "import { f } from './b.js';\nfunction r() { f(); }\n"}
    w = jsworld(tmp_path, files)
    r = w.call("use.js", "f")
    assert r.status == "EXACT" and r.evidence["method"] == r.method
    assert {"a.js", "b.js", "use.js"} <= set(r.evidence["completeness"]["consulted"])
    assert r.evidence["target_key"] == {"path": "a.js", "qualified_name": "f"}
    assert len(json.dumps(r.evidence, separators=(",", ":"))) <= 2048
    again = jsworld(tmp_path / "again", files).call("use.js", "f")
    assert again.evidence == r.evidence                                                    # no ids, no timestamps


def test_the_resolver_declares_what_it_handles():
    assert JavaScriptResolver.languages == ("javascript",)
    assert JavaScriptResolver.handles_calls and JavaScriptResolver.handles_hierarchy
    assert JavaScriptResolver.version >= 1


@pytest.mark.parametrize("src", ["", "// only a comment\n", "export {};\n", "module.exports = {};\n"])
def test_degenerate_files_resolve_without_error(tmp_path, src):
    w = jsworld(tmp_path, {"m.js": src})
    assert w.results == {} and w.call_results == {}
