"""Incremental resolution of a MIXED JavaScript/TypeScript repository: incremental == fresh full resolution after random edits that cross the
language boundary (a TypeScript edit must re-resolve the JavaScript files that import it, and the reverse)."""
from __future__ import annotations

import random

import pytest
from sqlalchemy import select

from database.models import FunctionCall, Import

from .test_resolution_incremental import diff_states, fresh_full_state, step_incremental, stored_state, write_tree
from .test_schema_v2 import count, make_main

BASE = {
    "src/lib.ts": "export function make(n: number): Box { return new Box(n); }\nexport class Box { constructor(public n: number) {}\n  open(): void {} }\n",
    "src/legacy.js": "function oldHelper() { return 1; }\nclass Base { run() { return 1; } }\nmodule.exports = { oldHelper, Base };\n",
    "src/app.js": ("import { make, Box } from './lib';\nfunction main() {\n  const b = make(1);\n  b.open();\n  return new Box(2).open();\n}\n"
                   "class Mine extends Box {\n  extra() { return this.open(); }\n}\n"),
    "src/consumer.ts": ("import { oldHelper, Base } from './legacy';\nexport function go() { return oldHelper(); }\n"
                        "export class Child extends Base {\n  more() { return this.run(); }\n}\n"),
    "src/shared/index.ts": "export { make } from '../lib';\n",
    "src/use_shared.js": "import { make } from './shared';\nmake(1);\n",
}
VARIANTS = {
    "src/lib.ts": [BASE["src/lib.ts"], "export class Box { constructor(public n: number) {} }\nexport function make(n: number): Box { return new Box(n); }\n",
                   "export function make() { return 1; }\n", "export class Renamed {}\nexport function make(): Renamed { return new Renamed(); }\n",
                   "export function make( {\n", None],
    "src/legacy.js": [BASE["src/legacy.js"], "module.exports = { oldHelper: function() {} };\n", "class Base { }\nmodule.exports = { Base };\n", None],
    "src/app.js": [BASE["src/app.js"], "import { make } from './lib.js';\nmake(1);\n", "const { make } = require('./lib');\nmake(1);\n", None],
    "src/consumer.ts": [BASE["src/consumer.ts"], "import { Base } from './legacy.js';\nexport class C2 extends Base { m() { return this.run(); } }\n", None],
    "src/shared/index.ts": [BASE["src/shared/index.ts"], "export * from '../lib';\n", "export { make } from '../legacy';\n", None],
}
EXTRAS = {
    "src/lib.js": "export function make() { return 2; }\nexport class Box { open() {} }\n",             # a .js sibling: JS wins for JS importers, TS wins for TS
    "src/legacy.ts": "export function oldHelper(): number { return 2; }\nexport class Base { run(): number { return 2; } }\n",
    "src/extra.ts": "import { make } from './lib';\nmake(2);\n", "src/extra.js": "import { oldHelper } from './legacy';\noldHelper();\n",
}
MOVES = {"src/lib.ts": "src/lib2.ts", "src/legacy.js": "src/legacy2.js"}


def random_edit(rng, current):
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


@pytest.mark.parametrize("seed", range(16))
def test_mixed_incremental_equals_full_after_random_edits(db, make_repo, tmp_path, seed):
    rng = random.Random(seed)
    root = tmp_path / "tree"
    current = dict(BASE)
    write_tree(root, current)
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental(db, repo, snap, root)
    assert diff_states(stored_state(db, repo), fresh_full_state(db, make_repo, root)) == []
    for step in range(7):
        what = random_edit(rng, current)
        write_tree(root, current)
        step_incremental(db, repo, snap, root)
        problems = diff_states(stored_state(db, repo), fresh_full_state(db, make_repo, root))
        assert problems == [], f"seed {seed} step {step} after {what}:\n" + "\n".join(problems[:6])


def project(db, make_repo, tmp_path):
    root = tmp_path / "tree"
    write_tree(root, dict(BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental(db, repo, snap, root)
    return repo, snap, root


def test_cross_language_imports_are_stored_as_inferred_with_the_assumption(db, make_repo, tmp_path):
    repo, _, _ = project(db, make_repo, tmp_path)
    row = db.scalar(select(Import).where(Import.repo_id == repo, Import.module_name == "./lib", Import.imported_name == "make"))
    assert row.resolution == "INFERRED" and row.target_file_id is not None and "cross_language_module" in row.evidence["caveats"]
    assert count(db, Import, repo_id=repo, resolution="PENDING") == 0 and count(db, FunctionCall, repo_id=repo, resolution="PENDING") == 0


def test_a_typescript_edit_re_resolves_the_javascript_files_that_use_it(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "src/lib.ts").write_text(VARIANTS["src/lib.ts"][2])                    # Box and its method are gone
    _, out = step_incremental(db, repo, snap, root)
    assert out.resolvers["javascript"].dirty_files >= 2
    r = db.scalar(select(Import).where(Import.repo_id == repo, Import.module_name == "./lib", Import.imported_name == "Box"))
    assert r.resolution == "UNRESOLVED"


def test_a_javascript_edit_re_resolves_the_typescript_files_that_use_it(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "src/legacy.js").write_text("module.exports = { oldHelper: function() {} };\n")
    _, out = step_incremental(db, repo, snap, root)
    assert out.resolvers["typescript"].dirty_files >= 1
    r = db.scalar(select(Import).where(Import.repo_id == repo, Import.module_name == "./legacy", Import.imported_name == "Base"))
    assert r.resolution == "UNRESOLVED"


def test_the_same_edit_without_boundary_crossing_leaves_the_other_language_alone(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "src/unrelated.js").write_text("export const z = 1;\n")
    _, out = step_incremental(db, repo, snap, root)
    assert out.resolvers["typescript"].calls_write.changed == 0 and out.resolvers["typescript"].imports_write.changed == 0
