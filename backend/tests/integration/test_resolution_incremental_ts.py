"""Incremental resolution of TypeScript: incremental == fresh full resolution after random edits (declared types, interfaces,
`.js`-to-`.ts` specifiers, type-only imports, overloads, PARTIAL files)."""
from __future__ import annotations

import random

import pytest
from sqlalchemy import select, text

from app.resolution.typescript.resolver import TypeScriptResolver
from database.models import FunctionCall, Import

from .test_resolution_incremental import diff_states, fresh_full_state, step_incremental, stored_state, write_tree
from .test_schema_v2 import count, make_main

BASE = {
    "lib/repo.ts": "export class Repo {\n  save(x: number): void {}\n  load(): Repo { return this; }\n}\n\nexport function make(): Repo { return new Repo(); }\n",
    "lib/store.ts": ("import type { Repo } from \"./repo.js\";\n\nexport interface IStore { put(r: Repo): void; }\n\n"
                     "export class Store implements IStore {\n  constructor(private repo: Repo) {}\n  put(r: Repo): void { this.repo.save(1); r.save(2); }\n}\n"),
    "lib/index.ts": "export * from \"./repo.js\";\nexport { Store } from \"./store.js\";\nexport type { IStore } from \"./store.js\";\n",
    "util/index.ts": "export { tool } from \"./tools\";\n",
    "util/tools.ts": "export function tool(a: string): string;\nexport function tool(a: number): number;\nexport function tool(a: any): any { return a; }\n",
    "app.ts": ("import { tool } from \"./util\";\nimport { Repo, make, Store } from \"./lib\";\nimport type { IStore } from \"./lib\";\n\n"
               "function main(s: IStore, r: Repo | null) {\n  tool(\"a\");\n  s.put(make());\n  r.save(1);\n  make().load().save(2);\n  return new Store(make());\n}\n"),
    "shape.ts": ("export abstract class Shape { abstract area(): number; describe(): string { return String(this.area()); } }\n"
                 "export class Sq extends Shape { area(): number { return 1; } }\n"),
    "use.ts": "import { Sq, Shape } from \"./shape\";\n\nfunction g(s: Shape) { return s.area() + new Sq().area(); }\n",
}
VARIANTS = {
    "lib/repo.ts": [BASE["lib/repo.ts"], "export class Repo {\n  load(): Repo { return this; }\n}\n\nexport function make(): Repo { return new Repo(); }\n",
                    "export interface Repo { save(x: number): void }\nexport function make(): Repo { return null as any; }\n",
                    "export class Renamed {}\nexport function make() { return 1; }\n",
                    "export class Repo {\n  save(x: number): void {}\n}\nconst x = ;\nexport function make(): Repo { return new Repo(); }\n", None],
    "lib/store.ts": [BASE["lib/store.ts"], "import { Repo } from \"./repo.js\";\n\nexport class Store {\n  constructor(private repo: Repo) {}\n  put(r: Repo): void { r.save(2); }\n}\n", None],
    "lib/index.ts": [BASE["lib/index.ts"], "export * from \"./repo.js\";\nexport * from \"./store.js\";\n", None],
    "util/tools.ts": [BASE["util/tools.ts"], "export function other() {}\n", "export function tool(a: string): string { return a; }\n", None],
    "util/index.ts": [BASE["util/index.ts"], "export * from \"./tools\";\n", None],
    "app.ts": [BASE["app.ts"], "import { make } from \"./lib\";\n\nfunction main(r: any) { make().save(1); r.x(); }\n"],
    "shape.ts": [BASE["shape.ts"], "export abstract class Shape { abstract area(): number; }\nexport class Sq extends Shape {}\n", None],
    "use.ts": [BASE["use.ts"], None],
}
EXTRAS = {
    "lib/repo.tsx": "export class Repo { other() {} }\n",                                  # .ts beats .tsx: must change nothing
    "util/tools.d.ts": "export declare function tool(a: boolean): boolean;\n",
    "lib/extra.ts": "import { Repo } from \"./repo.js\";\n\nexport class E extends Repo {\n  save(x: number): void {}\n}\n",
    "util/more.ts": "export function tool() {}\n",
}
MOVES = {"util/tools.ts": "util/tools2.ts", "lib/store.ts": "lib/store2.ts"}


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


@pytest.mark.parametrize("seed", range(14))
def test_incremental_resolution_equals_full_resolution_after_random_edits(db, make_repo, tmp_path, seed):
    rng = random.Random(seed)
    root = tmp_path / "tree"
    current = dict(BASE)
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


def project(db, make_repo, tmp_path):
    root = tmp_path / "tree"
    write_tree(root, dict(BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental(db, repo, snap, root)
    return repo, snap, root


def test_the_first_scan_resolves_every_typescript_reference_and_stores_hierarchy_edges(db, make_repo, tmp_path):
    repo, _, _ = project(db, make_repo, tmp_path)
    assert count(db, FunctionCall, repo_id=repo, resolution="PENDING") == 0 and count(db, Import, repo_id=repo, resolution="PENDING") == 0
    rels = {t for (t,) in db.execute(text("SELECT DISTINCT relationship_type FROM relationships WHERE repo_id = :r"), {"r": repo})}
    assert {"INHERITS", "IMPLEMENTS", "OVERRIDES"} <= rels


def test_an_unchanged_rescan_re_resolves_nothing(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    stats, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["typescript"]
    assert (stats.changed, st.dirty_files, st.calls_write.changed, st.imports_write.changed) == ([], 0, 0, 0)


def test_editing_a_type_re_resolves_the_files_that_use_it_as_a_declared_type(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "lib/repo.ts").write_text(VARIANTS["lib/repo.ts"][1])                         # save() removed
    _, out = step_incremental(db, repo, snap, root)
    assert 3 <= out.resolvers["typescript"].dirty_files < out.resolvers["typescript"].files
    r = db.scalar(select(FunctionCall).where(FunctionCall.repo_id == repo, FunctionCall.called_name == "save",
                                             FunctionCall.extra["callee_expr"].astext == "r.save"))
    assert r.resolution == "UNRESOLVED" and r.reason_code in ("member_not_found", "union_type")


def test_a_new_typescript_resolver_version_re_resolves_everything(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    monkeypatch.setattr(TypeScriptResolver, "version", TypeScriptResolver.version + 1)
    _, out = step_incremental(db, repo, snap, root)
    assert out.resolvers["typescript"].calls_write.changed == count(db, FunctionCall, repo_id=repo)
