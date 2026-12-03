"""
Incremental resolution of JavaScript: the same differential guard as for Python. After any sequence of edits the state
stored by INCREMENTAL resolution must equal a from-scratch scan plus FULL resolution of the same files.
"""
from __future__ import annotations

import random

import pytest
from sqlalchemy import select

from app.resolution.javascript.resolver import JavaScriptResolver
from database.models import File, FunctionCall, Import

from .test_resolution_incremental import diff_states, fresh_full_state, step_incremental, stored_state, write_tree
from .test_schema_v2 import count, make_main

BASE = {
    "lib/base.js": "export class Root {\n  run() { return 1; }\n  stop() { return 2; }\n}\n\nexport function helper() { return 3; }\n",
    "lib/mid.js": ("import { Root, helper } from \"./base.js\";\n\nexport class Mid extends Root {\n  run() { return super.run(); }\n"
                   "  go() { this.stop(); return helper(); }\n}\n"),
    "lib/leaf.js": ("import * as mid from \"./mid.js\";\nimport { Mid } from \"./mid.js\";\n\nexport class Leaf extends Mid {\n"
                    "  x() { this.go(); return new mid.Mid().run(); }\n}\n"),
    "lib/index.js": "export * from \"./base.js\";\nexport { Mid } from \"./mid.js\";\n",
    "util/index.js": "export { tool } from \"./tools\";\n",
    "util/tools.js": "export function tool() { return 1; }\n",
    "app.js": ("import { tool } from \"./util\";\nimport * as base from \"./lib/base\";\nimport { u } from \"./src/utils\";\n\n"
               "function main() {\n  tool();\n  base.helper();\n  u();\n  return undefinedName();\n}\n"),
    "typed.js": "import { Root } from \"./lib/index.js\";\n\nexport function f() {\n  const r = new Root();\n  r.run();\n  return r.nope();\n}\n",
    "cjs.js": "const { helper } = require(\"./lib/base.js\");\nconst t = require(\"./util/tools\");\nmodule.exports = { go: () => helper(), t };\n",
    "star.js": "import { helper, Mid } from \"./lib/index.js\";\n\nfunction g() { return helper(); }\n",
    "src/utils.js": "export function u() { return 1; }\n",
}
VARIANTS = {
    "lib/base.js": [BASE["lib/base.js"],
                    "export class Root {\n  run() { return 1; }\n}\n\nexport function helper() { return 3; }\n",            # stop() removed
                    "export class Root extends Missing {\n  run() { return 1; }\n  stop() { return 2; }\n}\nexport function helper() {}\n",
                    "export class Renamed {}\nexport function helper() { return 3; }\n",
                    "export class Root {\n  run() { return 1; }\n}\nconst x = ;\nexport function helper() {}\n",                   # PARTIAL
                    "module.exports = { helper() {} };\n",                                                                          # CommonJS
                    None],
    "lib/mid.js": [BASE["lib/mid.js"],
                   "import { Root } from \"./base.js\";\n\nexport class Mid extends Root {\n  go() { this.stop(); return helper(); }\n}\n",
                   "import * as b from \"./base.js\";\n\nexport class Mid extends b.Root {\n  run() { return super.run(); }\n  go() { return b.helper(); }\n}\n",
                   "export * from \"./base.js\";\nexport class Mid {}\n",
                   None],
    "lib/leaf.js": [BASE["lib/leaf.js"],
                    "import { Mid } from \"./mid.js\";\n\nexport class Leaf extends Mid {\n  x() { this.run(); return new Mid().missing(); }\n}\n",
                    None],
    "util/tools.js": [BASE["util/tools.js"], "export function other() {}\n", "export function tool() {}\nexport function tool() {}\n", None],
    "util/index.js": [BASE["util/index.js"], "export * from \"./tools\";\n", "export { tool } from \"./tools2\";\n", None],
    "app.js": [BASE["app.js"], "import * as t from \"./util/tools\";\n\nfunction main() { t.tool(); return t.nope(); }\n"],
    "typed.js": [BASE["typed.js"], "import { Root as R } from \"./lib/index.js\";\n\nexport function f(p) {\n  const r = new R();\n  r.stop();\n  p.run();\n}\n", None],
    "cjs.js": [BASE["cjs.js"], "const base = require(\"./lib/base\");\nmodule.exports = base.helper;\n", None],
    "star.js": [BASE["star.js"], "export * from \"./lib/index.js\";\nimport { helper } from \"./lib/mid.js\";\nhelper();\n", None],
}
EXTRAS = {
    "lib/base.jsx": "export function helper() { return 9; }\nexport class Root {}\n",              # makes `./lib/base` ambiguous
    "util/tools.mjs": "export function tool() { return 4; }\n",
    "lib/extra.js": "import { Root } from \"./base.js\";\n\nexport class E extends Root {\n  run() { return 9; }\n}\n",
    "util/more.js": "export function tool() { return 3; }\n",
    "src/utils/index.js": "export function u() { return 2; }\n",
}
MOVES = {"util/tools.js": "util/tools2.js", "lib/mid.js": "lib/mid2.js", "src/utils.js": "lib2/utils.js"}


def random_edit(rng: random.Random, current: dict) -> tuple[str, str]:
    kind = rng.choice(["edit", "edit", "edit", "add", "remove_extra", "move"])
    if kind == "edit":
        path = rng.choice(sorted(VARIANTS))
        current[path] = rng.choice(VARIANTS[path])
        return "edit", path
    if kind == "add":
        path = rng.choice(sorted(EXTRAS))
        current[path] = EXTRAS[path]
        return "add", path
    if kind == "remove_extra":
        present = [p for p in EXTRAS if current.get(p)]
        if present:
            path = rng.choice(sorted(present))
            current[path] = None
            return "remove", path
        return "noop", ""
    src = rng.choice(sorted(MOVES))
    if current.get(src):
        current[MOVES[src]], current[src] = current[src], None
        return "move", f"{src}->{MOVES[src]}"
    return "noop", ""


@pytest.mark.parametrize("seed", range(14))
def test_incremental_resolution_equals_full_resolution_after_random_edits(db, make_repo, tmp_path, seed):
    rng = random.Random(seed)
    root = tmp_path / "tree"
    current: dict = dict(BASE)
    write_tree(root, current)
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental(db, repo, snap, root)
    assert diff_states(stored_state(db, repo), fresh_full_state(db, make_repo, root)) == []
    for step in range(6):
        what = random_edit(rng, current)
        write_tree(root, current)
        step_incremental(db, repo, snap, root)
        problems = diff_states(stored_state(db, repo), fresh_full_state(db, make_repo, root))
        assert problems == [], f"seed {seed} step {step} after {what}:\n" + "\n".join(problems[:6])


def project(db, make_repo, tmp_path, files=None):
    root = tmp_path / "tree"
    write_tree(root, dict(files or BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental(db, repo, snap, root)
    return repo, snap, root


def test_the_first_scan_resolves_every_javascript_reference_and_stores_the_class_edges(db, make_repo, tmp_path):
    repo, _, _ = project(db, make_repo, tmp_path)
    assert count(db, FunctionCall, repo_id=repo, resolution="PENDING") == 0 and count(db, Import, repo_id=repo, resolution="PENDING") == 0
    assert count(db, FunctionCall, repo_id=repo) > 10
    rels = {(t, ) for (t,) in db.execute(__import__("sqlalchemy").text("SELECT DISTINCT relationship_type FROM relationships WHERE repo_id = :r"), {"r": repo})}
    assert {("INHERITS",), ("OVERRIDES",)} <= rels


def test_an_unchanged_rescan_re_resolves_nothing(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    stats, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["javascript"]
    assert (stats.changed, st.dirty_files, st.calls_write.changed, st.imports_write.changed) == ([], 0, 0, 0)


def test_editing_a_hub_re_resolves_its_dependents_and_not_the_rest(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "lib/base.js").write_text(VARIANTS["lib/base.js"][1])                          # stop() removed
    _, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["javascript"]
    assert 4 <= st.dirty_files < st.files
    stop = db.scalar(select(FunctionCall).join(File, File.file_id == FunctionCall.source_file_id)
                     .where(FunctionCall.repo_id == repo, File.file_path == "lib/mid.js", FunctionCall.called_name == "stop"))
    assert (stop.resolution, stop.reason_code) == ("UNRESOLVED", "member_not_found")


def test_a_new_file_makes_an_import_of_an_unchanged_file_ambiguous(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    imp = db.scalar(select(Import).where(Import.repo_id == repo, Import.module_name == "./lib/base", Import.imported_name == "*"))
    assert imp.resolution == "EXACT"
    (root / "lib" / "base.jsx").write_text(EXTRAS["lib/base.jsx"])
    step_incremental(db, repo, snap, root)
    db.expire_all()
    assert db.get(Import, imp.import_id).resolution == "AMBIGUOUS"


def test_a_new_javascript_resolver_version_re_resolves_everything(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    monkeypatch.setattr(JavaScriptResolver, "version", JavaScriptResolver.version + 1)
    _, out = step_incremental(db, repo, snap, root)
    assert out.resolvers["javascript"].calls_write.changed == count(db, FunctionCall, repo_id=repo)
    assert {v for (v,) in db.execute(select(FunctionCall.resolver_version).where(FunctionCall.repo_id == repo))} == {JavaScriptResolver.version}


def test_re_extracting_a_file_does_not_duplicate_its_module_level_variables(db, make_repo, tmp_path):
    """Module-level variables have no symbol, so deleting symbols did not reach them: a rescan left a second copy."""
    from sqlalchemy import text
    files = dict(BASE, **{"consts.js": "export const X = 1;\nexport const Y = 2;\n"})
    repo, snap, root = project(db, make_repo, tmp_path, files)

    def variables():
        return db.execute(text("SELECT count(*), count(DISTINCT (file_id, variable_name, line_number)) FROM variables "
                               "WHERE repo_id = :r"), {"r": repo}).one()
    total, distinct = variables()
    assert total == distinct > 0
    for body in ("export const X = 1;\nexport const Y = 3;\n", "export const X = 1;\nexport const Y = 3;\nexport const Z = 4;\n"):
        (root / "consts.js").write_text(body)
        step_incremental(db, repo, snap, root)
        total, distinct = variables()
        assert total == distinct
