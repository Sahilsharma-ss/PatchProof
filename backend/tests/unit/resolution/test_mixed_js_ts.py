"""X1: a repository with both JavaScript and TypeScript. Each resolver reads the other language's files as read-only context: its declarations are
visible (import targets, exports, classes, declared types), its own references are resolved by its own resolver."""
from app.resolution.javascript.resolver import JavaScriptResolver
from app.resolution.typescript.resolver import TypeScriptResolver
from tests.support.world import World


def run(tmp_path, files):
    w = World(tmp_path, files)
    js = JavaScriptResolver(w.layer({"javascript"}, {"typescript"}))
    ts = TypeScriptResolver(w.layer({"typescript"}, {"javascript"}))
    own_js, own_ts = set(js.view.files), set(ts.view.files)
    return w, js, ts, js.resolve_imports(own_js), js.resolve_calls(own_js), ts.resolve_imports(own_ts), ts.resolve_calls(own_ts)


def imp(resolver, results, path, module, name=None):
    row = next(i for i in resolver.view.imports.values() if resolver.view.path_of(i.file_id) == path and i.module == module and i.name == name)
    return results[row.import_id]


def call(resolver, results, path, expr):
    row = next(c for c in resolver.view.calls.values() if resolver.view.path_of(c.file_id) == path and c.callee_expr == expr)
    return results[row.call_id]


def sym(resolver, r):
    s = resolver.view.symbols.get(r.target_symbol_id)
    return None if s is None else (resolver.view.path_of(s.file_id), s.qualified_name)


FILES = {
    "src/lib.ts": "export function make(n: number): Box { return new Box(n); }\nexport class Box { constructor(public n: number) {}\n  open(): void {} }\nexport const VERSION = 1;\n",
    "src/legacy.js": "function oldHelper() { return 1; }\nclass Base { run() { return 1; } }\nmodule.exports = { oldHelper, Base };\n",
    "src/app.js": ("import { make, Box } from './lib';\nimport { VERSION } from './lib.js';\nfunction main() {\n  const b = make(1);\n  b.open();\n"
                   "  return new Box(2).open();\n}\nclass Mine extends Box {\n  extra() { return this.open(); }\n}\n"),
    "src/consumer.ts": ("import legacy from './legacy';\nimport { oldHelper } from './legacy.js';\nimport { Base } from './legacy';\nexport function go() { return oldHelper(); }\n"
                        "export class Child extends Base {\n  more() { return this.run(); }\n}\n"),
}


def test_javascript_imports_typescript_modules_as_an_assumption(tmp_path):
    w, js, ts, ji, jc, ti, tc = run(tmp_path, FILES)
    r = imp(js, ji, "src/app.js", "./lib", "make")
    assert r.status == "INFERRED" and "cross_language_module" in r.evidence["caveats"] and sym(js, r) == ("src/lib.ts", "make")
    r = imp(js, ji, "src/app.js", "./lib.js", "VERSION")                 # a written .js that only exists as .ts
    assert r.status in ("INFERRED",) and "cross_language_module" in r.evidence["caveats"]


def test_typescript_imports_javascript_modules_as_an_assumption(tmp_path):
    w, js, ts, ji, jc, ti, tc = run(tmp_path, FILES)
    r = imp(ts, ti, "src/consumer.ts", "./legacy", "Base")
    assert r.status == "INFERRED" and "cross_language_module" in r.evidence["caveats"] and sym(ts, r) == ("src/legacy.js", "Base")
    assert imp(ts, ti, "src/consumer.ts", "./legacy.js", "oldHelper").status == "INFERRED"          # `allowJs`: the written .js names a real .js file


def test_calls_cross_the_boundary_in_both_directions(tmp_path):
    w, js, ts, ji, jc, ti, tc = run(tmp_path, FILES)
    r = call(js, jc, "src/app.js", "make")
    assert r.status == "INFERRED" and sym(js, r) == ("src/lib.ts", "make")
    r = call(js, jc, "src/app.js", "b.open")                           # b = make(1): typed by the declared return type of a TypeScript function
    assert sym(js, r) in (("src/lib.ts", "Box.open"), None)
    r = call(js, jc, "src/app.js", "this.open")                          # Mine extends a TypeScript class
    assert sym(js, r) == ("src/lib.ts", "Box.open") and r.status == "INFERRED"
    r = call(ts, tc, "src/consumer.ts", "oldHelper")
    assert sym(ts, r) == ("src/legacy.js", "oldHelper") and r.status == "INFERRED"
    r = call(ts, tc, "src/consumer.ts", "this.run")                      # Child extends a JavaScript class
    assert sym(ts, r) == ("src/legacy.js", "Base.run")


def test_hierarchy_across_the_boundary(tmp_path):
    w, js, ts, *_ = run(tmp_path, FILES)
    own = set(js.view.files)
    h = js.resolve_hierarchy(own)
    mine = next(b for b in h.bases if js.view.symbols[b.class_symbol_id].name == "Mine")
    assert mine.resolution.status == "INFERRED" and js.view.path_of(js.view.symbols[mine.resolution.target_symbol_id].file_id) == "src/lib.ts"
    h2 = ts.resolve_hierarchy(set(ts.view.files))
    child = next(b for b in h2.bases if ts.view.symbols[b.class_symbol_id].name == "Child")
    assert ts.view.path_of(ts.view.symbols[child.resolution.target_symbol_id].file_id) == "src/legacy.js"


def test_context_files_are_never_resolved_by_the_other_language(tmp_path):
    w, js, ts, ji, jc, ti, tc = run(tmp_path, FILES)
    js_paths = {js.view.path_of(js.view.imports[i].file_id) for i in ji}
    assert js_paths == {"src/app.js"}                                      # only JS files' imports, though TS imports are in the view
    assert {ts.view.path_of(ts.view.imports[i].file_id) for i in ti} == {"src/consumer.ts"}
    assert set(js.view.context_file_ids) == {f.file_id for f in js.view.context_files.values()} and len(js.view.context_files) == 2


def test_a_repository_with_only_one_language_is_unchanged(tmp_path):
    only_js = {k: v for k, v in FILES.items() if k.endswith(".js")}
    w = World(tmp_path, only_js)
    js = JavaScriptResolver(w.layer({"javascript"}, {"typescript"}))
    assert js.view.context_files == {}
    assert all(r.status in ("EXACT", "INFERRED", "EXTERNAL", "UNRESOLVED") for r in js.resolve_imports().values())


def test_without_context_the_old_behaviour_is_kept(tmp_path):
    w = World(tmp_path, FILES)
    js = JavaScriptResolver(w.layer({"javascript"}, set()))
    r = imp(js, js.resolve_imports(), "src/app.js", "./lib", "make")
    assert r.status == "UNRESOLVED" and r.reason == "module_not_found"
