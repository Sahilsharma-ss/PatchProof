"""
Incremental resolution of Java: the same differential guard as for Python and JavaScript. After any sequence of edits the
state stored by INCREMENTAL resolution must equal a from-scratch scan plus FULL resolution of the same files.
Java adds a cross-file dependency the others lack: a name can resolve through the PACKAGE (same-package classes) and
through on-demand imports, so adding or removing any file of a package can change the meaning of an unchanged file.
"""
from __future__ import annotations

import random

import pytest
from sqlalchemy import select, text

from app.resolution.java.resolver import JavaResolver
from database.models import File, FunctionCall, Import

from .test_resolution_incremental import diff_states, fresh_full_state, step_incremental, stored_state, write_tree
from .test_schema_v2 import count, make_main

BASE = {
    "lib/Root.java": "package lib;\n\npublic class Root {\n  public void run() {}\n  public void stop() {}\n  public static Root make() { return new Root(); }\n}\n",
    "lib/Greeter.java": "package lib;\n\npublic interface Greeter {\n  void greet(String who);\n}\n",
    "lib/Mid.java": ("package lib;\n\npublic class Mid extends Root implements Greeter {\n  @Override public void run() { super.run(); }\n"
                     "  public void greet(String who) { stop(); helper(who); }\n  static void helper(String s) {}\n  static void helper(int s) {}\n}\n"),
    "util/Tools.java": "package util;\n\npublic final class Tools {\n  public static int tool() { return 1; }\n  public static int tool(int x) { return x; }\n}\n",
    "app/Main.java": ("package app;\n\nimport lib.*;\nimport util.Tools;\nimport static util.Tools.tool;\n\npublic class Main {\n"
                      "  void main(Mid m, Greeter g) {\n    m.run();\n    m.greet(\"x\");\n    g.greet(\"y\");\n    Tools.tool();\n    tool(2);\n"
                      "    Root.make().stop();\n    undefinedName();\n    new Mid().nope();\n  }\n}\n"),
    "app/Local.java": "package app;\n\nclass Local {\n  void a() { b(); c(); }\n  void b() {}\n}\n",
    "app/Use.java": "package app;\n\nimport lib.Mid;\n\nclass Use {\n  void u(Local l) { l.a(); l.b(); new Mid().stop(); }\n}\n",
}
VARIANTS = {
    "lib/Root.java": [BASE["lib/Root.java"],
                      "package lib;\n\npublic class Root {\n  public void run() {}\n}\n",                                    # stop() removed
                      "package lib;\n\npublic class Root extends Missing {\n  public void run() {}\n  public void stop() {}\n}\n",
                      "package lib;\n\npublic class Renamed {}\n",
                      "package lib;\n\npublic class Root {\n  public void run() {}\n  void bad( { }\n}\n",                   # PARTIAL
                      "package lib;\n\npublic class Root {\n  public void run(int x) {}\n  public void stop() {}\n  public static Root make() { return null; }\n}\n",
                      None],
    "lib/Mid.java": [BASE["lib/Mid.java"],
                     "package lib;\n\npublic class Mid extends Root {\n  public void greet(String who) { stop(); }\n}\n",
                     "package lib;\n\npublic class Mid extends Root implements Greeter, Runnable {\n  public void run() {}\n  public void greet(String w) {}\n}\n",
                     "package lib;\n\npublic class Mid {\n}\n",
                     None],
    "lib/Greeter.java": [BASE["lib/Greeter.java"], "package lib;\n\npublic interface Greeter {\n  void greet(String who);\n  void run();\n}\n", None],
    "util/Tools.java": [BASE["util/Tools.java"], "package util;\n\npublic final class Tools {\n  public static int other() { return 1; }\n}\n",
                        "package util;\n\npublic final class Tools {\n  static int tool() { return 1; }\n  public static int tool(int x) { return x; }\n  public static int tool(long x) { return 0; }\n}\n", None],
    "app/Main.java": [BASE["app/Main.java"], "package app;\n\nimport util.*;\n\nclass Main {\n  void main(Local l) { Tools.tool(1); l.a(); }\n}\n"],
    "app/Local.java": [BASE["app/Local.java"], "package app;\n\nclass Local {\n  void a() { c(); }\n  void c() {}\n}\n",
                       "package app;\n\nclass Local extends lib.Root {\n  void a() { run(); b(); }\n}\n", None],
    "app/Use.java": [BASE["app/Use.java"], "package app;\n\nimport lib.*;\nimport util.*;\n\nclass Use {\n  void u(Mid m) { m.run(); Tools.tool(); }\n}\n", None],
}
EXTRAS = {
    "app/Tools.java": "package app;\n\nclass Tools { static int tool() { return 7; } }\n",            # a single-type import still wins over it
    "app/Mid.java": "package app;\n\nclass Mid { void nope() {} }\n",                                   # ... but it beats the on-demand `lib.*`
    "lib/Extra.java": "package lib;\n\npublic class Extra extends Root {\n  public void run() { stop(); }\n}\n",
    "util/Root.java": "package util;\n\npublic class Root { public static Root make() { return null; } }\n",   # makes `Root` ambiguous for `import lib.*; import util.*;`
    "lib/Greeter2.java": "package lib;\n\npublic interface Greeter2 extends Greeter {}\n",
}
MOVES = {"util/Tools.java": "util2/Tools.java", "lib/Mid.java": "lib/Mid2.java"}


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


def test_the_first_scan_resolves_every_java_reference_and_stores_the_class_edges(db, make_repo, tmp_path):
    repo, _, _ = project(db, make_repo, tmp_path)
    assert count(db, FunctionCall, repo_id=repo, resolution="PENDING") == 0 and count(db, Import, repo_id=repo, resolution="PENDING") == 0
    assert count(db, FunctionCall, repo_id=repo) > 10
    rels = {t for (t,) in db.execute(text("SELECT DISTINCT relationship_type FROM relationships WHERE repo_id = :r"), {"r": repo})}
    assert {"INHERITS", "IMPLEMENTS", "OVERRIDES"} <= rels


def test_an_unchanged_rescan_re_resolves_nothing(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    stats, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["java"]
    assert (stats.changed, st.dirty_files, st.calls_write.changed, st.imports_write.changed) == ([], 0, 0, 0)


def test_editing_a_hub_re_resolves_its_dependents_and_not_the_rest(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "lib/Root.java").write_text(VARIANTS["lib/Root.java"][1])                       # stop() removed
    _, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["java"]
    assert 3 <= st.dirty_files < st.files
    stop = db.scalar(select(FunctionCall).join(File, File.file_id == FunctionCall.source_file_id)
                     .where(FunctionCall.repo_id == repo, File.file_path == "lib/Mid.java", FunctionCall.called_name == "stop"))
    assert (stop.resolution, stop.reason_code) == ("UNRESOLVED", "name_not_found")


def test_a_new_class_in_the_package_changes_the_meaning_of_an_unchanged_file(db, make_repo, tmp_path):
    """`Mid` in app/Main.java comes from the on-demand `import lib.*`; a class `app.Mid` is a closer scope, though no import names it."""
    repo, snap, root = project(db, make_repo, tmp_path)
    call = db.scalar(select(FunctionCall).join(File, File.file_id == FunctionCall.source_file_id)
                     .where(FunctionCall.repo_id == repo, File.file_path == "app/Main.java", FunctionCall.called_name == "nope"))
    assert (call.resolution, call.reason_code) == ("UNRESOLVED", "member_not_found")
    (root / "app" / "Mid.java").write_text(EXTRAS["app/Mid.java"])
    step_incremental(db, repo, snap, root)
    db.expire_all()
    again = db.get(FunctionCall, call.call_id)
    assert again.resolution == "EXACT" and again.target_symbol_id is not None


def test_a_new_java_resolver_version_re_resolves_everything(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    monkeypatch.setattr(JavaResolver, "version", JavaResolver.version + 1)
    _, out = step_incremental(db, repo, snap, root)
    assert out.resolvers["java"].calls_write.changed == count(db, FunctionCall, repo_id=repo)
    assert {v for (v,) in db.execute(select(FunctionCall.resolver_version).where(FunctionCall.repo_id == repo))} == {JavaResolver.version}
