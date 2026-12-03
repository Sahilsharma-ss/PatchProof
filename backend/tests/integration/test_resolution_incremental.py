"""
R6: incremental resolution. The guard is differential: after any sequence of edits, the state stored by INCREMENTAL
resolution must equal the state of a from-scratch scan plus FULL resolution of the same files (design doc 08,
sections 9.3 and 15). Ids differ between repositories, so states are compared by paths, names and lines.
"""
from __future__ import annotations

import random
import shutil

import pytest
from sqlalchemy import select, text

from app.resolution import planner
from app.resolution.python.resolver import RESOLVER_VERSION
from app.resolution.service import ChangeSet, resolve_incremental, resolve_snapshot
from database.models import File, FunctionCall, Import

from .test_schema_v2 import count, make_main, scan

# ---------------------------------------------------------------------------- a small, interdependent Python project

BASE = {
    "base.py": "class Root:\n    def run(self):\n        return 1\n\n    def stop(self):\n        return 2\n\n\ndef helper():\n    return 3\n",
    "mid.py": ("from base import Root, helper\n\n\nclass Mid(Root):\n    def run(self):\n        return super().run()\n\n"
               "    def go(self):\n        self.stop()\n        return helper()\n"),
    "leaf.py": ("import mid\nfrom mid import Mid\n\n\nclass Leaf(Mid):\n    def x(self):\n        self.go()\n        return mid.Mid().run()\n"),
    "util/__init__.py": "from .tools import tool\n",
    "util/tools.py": "def tool():\n    return 1\n",
    "app.py": ("from util import tool\nimport base\nimport utils\n\n\ndef main():\n    tool()\n    base.helper()\n    utils.u()\n"
               "    return undefined_name()\n"),
    "typed.py": "from base import Root\n\n\ndef f(r: Root):\n    r.run()\n    return r.nope()\n",
    "star.py": "from base import *\n\n\ndef g():\n    return helper()\n",
    "src/utils.py": "def u():\n    return 1\n",
}

# alternative contents per file (None = delete). The first entry of each list is the file's content in BASE.
VARIANTS = {
    "base.py": [BASE["base.py"],
                "class Root:\n    def run(self):\n        return 1\n\n\ndef helper():\n    return 3\n",                       # stop() removed
                "class Root(Exception):\n    def run(self):\n        return 1\n\n    def stop(self):\n        return 2\n\n\ndef helper():\n    return 3\n",
                "class Renamed:\n    pass\n\n\ndef helper():\n    return 3\n",                                              # Root renamed away
                "class Root:\n    def run(self):\n        return 1\n\nx = = 1\n\ndef helper():\n    return 3\n",           # PARTIAL
                "<<<<<<< HEAD\n=======\n>>>>>>> b\n",                                                                    # FAILED
                None],
    "mid.py": [BASE["mid.py"],
               "from base import Root\n\n\nclass Mid(Root):\n    def go(self):\n        self.stop()\n        return helper()\n",
               "import base\n\n\nclass Mid(base.Root):\n    def run(self):\n        return super().run()\n\n    def go(self):\n        return base.helper()\n",
               "from base import *\n\n\nclass Mid(Root):\n    def go(self):\n        return helper()\n",
               None],
    "leaf.py": [BASE["leaf.py"],
                "from mid import Mid\n\n\nclass Leaf(Mid):\n    def x(self):\n        self.run()\n        return Mid().missing()\n",
                None],
    "util/tools.py": [BASE["util/tools.py"], "def other():\n    return 2\n", "def tool():\n    return 1\n\n\ndef tool():\n    return 2\n", None],
    "util/__init__.py": [BASE["util/__init__.py"], "from .tools import *\n", "", None],
    "app.py": [BASE["app.py"], "import base\nimport util.tools\n\n\ndef main():\n    util.tools.tool()\n    return base.helper()\n"],
    "typed.py": [BASE["typed.py"], "from base import Root as R\n\n\ndef f(r: 'R', s: R):\n    r.run()\n    s.stop()\n", None],
    "star.py": [BASE["star.py"], "from mid import *\n\n\ndef g():\n    return helper()\n", None],
}
EXTRAS = {                           # files that may appear
    "lib/utils.py": "def u():\n    return 2\n",                      # a second root providing `utils`: makes `import utils` ambiguous
    "extra.py": "from base import Root\n\n\nclass E(Root):\n    def run(self):\n        return 9\n",
    "util/more.py": "def tool():\n    return 3\n",
    "pkg/__init__.py": "",
    "pkg/mod.py": "from base import helper\n\n\ndef k():\n    return helper()\n",
}


def write_tree(root, files: dict[str, str | None]):
    if root.exists():
        shutil.rmtree(root)
    for rel, text_ in files.items():
        if text_ is None:
            continue
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text_)
    root.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------- comparing stored state across repositories

def stored_state(db, repo) -> dict:
    def sym_key(symbol_id):
        r = db.execute(text("SELECT f.file_path, s.qualified_name, s.start_line FROM symbols s JOIN files f ON f.file_id = s.file_id "
                            "WHERE s.symbol_id = :i"), {"i": symbol_id}).one()
        return tuple(r)

    def file_path(file_id):
        return db.scalar(select(File.file_path).where(File.file_id == file_id)) if file_id else None

    def cands(**where):
        out = []
        for row in db.execute(text("SELECT candidate_file_id, candidate_symbol_id FROM reference_candidates WHERE "
                                   + " AND ".join(f"{k} = :{k}" for k in where)), where):
            out.append(("file", file_path(row[0])) if row[0] else ("sym", *sym_key(row[1])))
        return sorted(out, key=str)

    state: dict = {"files": dict(db.execute(select(File.file_path, File.parse_status).where(File.repo_id == repo)).all())}
    rows = {}
    for c, path in db.execute(select(FunctionCall, File.file_path).join(File, File.file_id == FunctionCall.source_file_id)
                              .where(FunctionCall.repo_id == repo)):
        key = (path, c.line_number, (c.extra or {}).get("callee_expr"), (c.extra or {}).get("column"))
        rows[key] = (c.resolution, c.resolution_method, c.reason_code, c.candidate_count, c.resolver_version, c.evidence,
                     sym_key(c.target_symbol_id) if c.target_symbol_id else None, cands(call_id=c.call_id))
    state["calls"] = rows
    rows = {}
    for i, path in db.execute(select(Import, File.file_path).join(File, File.file_id == Import.file_id).where(Import.repo_id == repo)):
        key = (path, i.line_number, i.module_name, i.imported_name, i.alias)
        rows[key] = (i.resolution, i.resolution_method, i.reason_code, i.candidate_count, i.resolver_version, i.evidence,
                     file_path(i.target_file_id), sym_key(i.target_symbol_id) if i.target_symbol_id else None,
                     cands(import_id=i.import_id))
    state["imports"] = rows
    state["edges"] = sorted(
        (r.relationship_type, sym_key(r.source_symbol_id), sym_key(r.target_symbol_id), r.resolution, r.resolution_method,
         str(r.evidence), r.line_number, r.resolver_version)
        for r in db.execute(text("SELECT relationship_type, source_symbol_id, target_symbol_id, resolution, resolution_method, "
                                 "evidence, line_number, resolver_version FROM relationships WHERE repo_id = :r"), {"r": repo}))
    state["bases"] = sorted((sym_key(r[0]), r[1], r[2]) for r in db.execute(text(
        "SELECT source_symbol_id, reference_name, resolution_status FROM unresolved_references "
        "WHERE repo_id = :r AND reference_type = 'BASE_CLASS'"), {"r": repo}))
    return state


def diff_states(a: dict, b: dict) -> list[str]:
    out = []
    for section in ("files", "edges", "bases"):
        if a[section] != b[section]:
            out.append(f"{section}: {a[section]!r} != {b[section]!r}")
    for section in ("calls", "imports"):
        for key in sorted(set(a[section]) | set(b[section]), key=str):
            if a[section].get(key) != b[section].get(key):
                out.append(f"{section} {key}:\n   incremental {a[section].get(key)}\n   scratch     {b[section].get(key)}")
    return out


def fresh_full_state(db, make_repo, root):
    repo = make_repo()
    snap = make_main(db, repo)
    scan(db, repo, snap.snapshot_id, root)
    resolve_snapshot(db, repo, snap.snapshot_id)
    db.flush()
    return stored_state(db, repo)


def step_incremental(db, repo, snap, root):
    stats = scan(db, repo, snap.snapshot_id, root)
    changes = ChangeSet({fid for fid, _ in stats.changed}, bool(stats.added or stats.deleted))
    out = resolve_incremental(db, repo, snap.snapshot_id, changes=changes)
    db.flush()
    return stats, out


# ---------------------------------------------------------------------------- the differential guard

def random_edit(rng: random.Random, current: dict[str, str | None]) -> tuple[str, str]:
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
    src = rng.choice(["util/tools.py", "mid.py", "src/utils.py"])                   # move a module to a new place
    if current.get(src):
        dst = {"util/tools.py": "util/tools2.py", "mid.py": "mid2.py", "src/utils.py": "lib2/utils.py"}[src]
        current[dst], current[src] = current[src], None
        return "move", f"{src}->{dst}"
    return "noop", ""


@pytest.mark.parametrize("seed", range(14))
def test_incremental_resolution_equals_full_resolution_after_random_edits(db, make_repo, tmp_path, seed):
    rng = random.Random(seed)
    root = tmp_path / "tree"
    current: dict[str, str | None] = dict(BASE)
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


# ---------------------------------------------------------------------------- targeted behaviour

def project(db, make_repo, tmp_path, files=None):
    root = tmp_path / "tree"
    write_tree(root, dict(files or BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental(db, repo, snap, root)
    return repo, snap, root


def dirty_paths(db, repo, out):
    st = out.resolvers["python"]
    return st.dirty_files


def stamps(db, repo):
    return {(p, c.line_number, c.called_name): c.resolved_at for c, p in db.execute(
        select(FunctionCall, File.file_path).join(File, File.file_id == FunctionCall.source_file_id).where(FunctionCall.repo_id == repo))}


def test_the_first_scan_resolves_everything(db, make_repo, tmp_path):
    repo, snap, _ = project(db, make_repo, tmp_path)
    assert count(db, FunctionCall, repo_id=repo, resolution="PENDING") == 0 and count(db, Import, repo_id=repo, resolution="PENDING") == 0


def test_an_unchanged_rescan_re_resolves_nothing_and_writes_nothing(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    before = stamps(db, repo)
    stats, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["python"]
    assert (stats.changed, st.dirty_files, st.calls_write.changed, st.imports_write.changed) == ([], 0, 0, 0)
    assert before == stamps(db, repo)


def test_editing_a_leaf_re_resolves_only_it_and_its_dependents(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    before = stamps(db, repo)
    (root / "leaf.py").write_text(VARIANTS["leaf.py"][1])
    stats, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["python"]
    assert [p for _, p in stats.changed] == ["leaf.py"] and st.dirty_files == 1 and not st.stage_a
    after = stamps(db, repo)
    assert {k for k in after if after[k] != before.get(k)} <= {k for k in after if k[0] == "leaf.py"}
    assert after[("app.py", 7, "tool")] == before[("app.py", 7, "tool")]                 # untouched files keep their stamps


def test_editing_a_hub_re_resolves_everything_that_depends_on_it(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "base.py").write_text(VARIANTS["base.py"][1])                                  # stop() removed
    stats, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["python"]
    # mid imports base, leaf imports mid (transitive), typed/star/app import base; util and src/utils do not
    assert st.dirty_files >= 6 and st.dirty_files < st.files
    stop = db.scalar(select(FunctionCall).join(File, File.file_id == FunctionCall.source_file_id)
                     .where(FunctionCall.repo_id == repo, File.file_path == "mid.py", FunctionCall.called_name == "stop"))
    assert (stop.resolution, stop.reason_code) == ("UNRESOLVED", "member_not_found")


def test_a_new_module_resolves_an_import_whose_own_file_never_changed(db, make_repo, tmp_path):
    files = {"app.py": "import pkgx.helper\n\n\ndef f():\n    return pkgx.helper.go()\n", "pkgx/__init__.py": ""}
    repo, snap, root = project(db, make_repo, tmp_path, files)
    imp = db.scalar(select(Import).where(Import.repo_id == repo, Import.module_name == "pkgx.helper"))
    assert (imp.resolution, imp.reason_code) == ("UNRESOLVED", "module_not_found")
    (root / "pkgx" / "helper.py").write_text("def go():\n    return 1\n")
    stats, out = step_incremental(db, repo, snap, root)
    assert out.resolvers["python"].stage_a                                                  # the file set changed
    db.expire_all()
    assert db.get(Import, imp.import_id).resolution == "EXACT"
    call = db.scalar(select(FunctionCall).where(FunctionCall.repo_id == repo, FunctionCall.called_name == "go"))
    assert (call.resolution, call.resolution_method) == ("EXACT", "module_attr")


def test_removing_one_of_two_roots_corrects_the_ambiguity_for_files_that_never_changed(db, make_repo, tmp_path):
    files = dict(BASE, **{"lib/utils.py": EXTRAS["lib/utils.py"]})
    repo, snap, root = project(db, make_repo, tmp_path, files)
    u = db.scalar(select(FunctionCall).where(FunctionCall.repo_id == repo, FunctionCall.called_name == "u"))
    assert u.resolution == "AMBIGUOUS" and u.candidate_count == 2
    (root / "lib" / "utils.py").unlink()
    step_incremental(db, repo, snap, root)
    db.expire_all()
    u = db.get(FunctionCall, u.call_id)
    assert (u.resolution, u.candidate_count) == ("EXACT", None)
    assert count(db, FunctionCall, repo_id=repo, resolution="AMBIGUOUS") == 0


def test_a_new_resolver_version_re_resolves_everything(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    from app.resolution.python import resolver as pyresolver
    monkeypatch.setattr(pyresolver.PythonResolver, "version", RESOLVER_VERSION + 1)
    stats, out = step_incremental(db, repo, snap, root)
    st = out.resolvers["python"]
    assert st.calls_write.changed == count(db, FunctionCall, repo_id=repo)              # files with no references need no work
    assert {v for (v,) in db.execute(select(FunctionCall.resolver_version).where(FunctionCall.repo_id == repo))} == {RESOLVER_VERSION + 1}


# ---------------------------------------------------------------------------- the planner

def test_dependencies_include_targets_candidates_and_consulted_files(db, make_repo, tmp_path):
    files = dict(BASE, **{"lib/utils.py": EXTRAS["lib/utils.py"]})
    repo, snap, _ = project(db, make_repo, tmp_path, files)
    ids = dict((p, i) for p, i in db.execute(select(File.file_path, File.file_id).where(File.repo_id == repo)))
    deps = planner.load_dependencies(db, repo, snap.snapshot_id, ["python"])
    assert ids["base.py"] in deps.deps[ids["mid.py"]]                                      # import target
    assert {ids["src/utils.py"], ids["lib/utils.py"]} <= deps.deps[ids["app.py"]]          # ambiguity candidates
    assert ids["util/tools.py"] in deps.deps[ids["util/__init__.py"]]                      # relative import
    rev = planner.reverse_closure({ids["base.py"]}, deps)
    assert {ids[p] for p in ("base.py", "mid.py", "leaf.py", "typed.py", "star.py", "app.py")} <= rev
    assert ids["util/tools.py"] not in rev and ids["src/utils.py"] not in rev


def test_results_that_cannot_be_traced_make_their_file_re_resolved_whenever_anything_is(db, make_repo, tmp_path):
    repo, snap, _ = project(db, make_repo, tmp_path)
    call = db.scalar(select(FunctionCall).join(File, File.file_id == FunctionCall.source_file_id)
                     .where(FunctionCall.repo_id == repo, File.file_path == "typed.py", FunctionCall.called_name == "run"))
    ev = dict(call.evidence)
    ev["completeness"] = dict(ev["completeness"], consulted_count=99)
    call.evidence = ev
    db.flush()
    deps = planner.load_dependencies(db, repo, snap.snapshot_id, ["python"])
    typed = db.scalar(select(File.file_id).where(File.repo_id == repo, File.file_path == "typed.py"))
    util = db.scalar(select(File.file_id).where(File.repo_id == repo, File.file_path == "util/tools.py"))
    assert deps.unbounded == {typed}
    assert typed in planner.reverse_closure({util}, deps) and planner.reverse_closure(set(), deps) == set()


def test_stale_files_are_pending_old_version_or_inconsistent_ambiguity(db, make_repo, tmp_path):
    files = dict(BASE, **{"lib/utils.py": EXTRAS["lib/utils.py"]})
    repo, snap, _ = project(db, make_repo, tmp_path, files)
    langs = ["python"]
    assert planner.stale_files(db, repo, snap.snapshot_id, langs, RESOLVER_VERSION) == set()
    assert planner.stale_files(db, repo, snap.snapshot_id, langs, RESOLVER_VERSION + 1) != set()            # older version
    db.execute(text("DELETE FROM reference_candidates WHERE repo_id = :r AND call_id IS NOT NULL"), {"r": repo})
    app = db.scalar(select(File.file_id).where(File.repo_id == repo, File.file_path == "app.py"))
    assert planner.stale_files(db, repo, snap.snapshot_id, langs, RESOLVER_VERSION) == {app}                # candidates vanished


_RESET_IMPORTS = ("UPDATE imports SET target_file_id = NULL, target_symbol_id = NULL, resolution = 'PENDING', evidence = NULL, "
                  "resolution_method = NULL, reason_code = NULL, candidate_count = NULL, resolver_version = NULL, resolved_at = NULL "
                  "WHERE repo_id = :r")
_RESET_CALLS = ("UPDATE function_calls SET target_symbol_id = NULL, resolution = 'PENDING', evidence = NULL, resolution_method = NULL, "
                "reason_code = NULL, candidate_count = NULL, resolver_version = NULL, resolved_at = NULL WHERE repo_id = :r")


@pytest.mark.parametrize("source, src, dst", [
    ("import_targets", "mid.py", "base.py"),
    ("import_candidates", "app.py", "lib/utils.py"),
    ("call_targets", "mid.py", "base.py"),
    ("call_candidates", "app.py", "lib/utils.py"),
    ("relationships", "leaf.py", "mid.py"),
])
def test_each_structural_dependency_source_provides_its_edges_on_its_own(db, make_repo, tmp_path, source, src, dst):
    """Defence in depth: with the evidence lists emptied and every OTHER source removed, this one still gives the edge."""
    files = dict(BASE, **{"lib/utils.py": EXTRAS["lib/utils.py"]})
    repo, snap, _ = project(db, make_repo, tmp_path, files)
    r = {"r": repo}
    for table in ("function_calls", "imports", "relationships"):
        db.execute(text(f"UPDATE {table} SET evidence = jsonb_set(evidence, '{{completeness,consulted}}', '[]') "
                        "WHERE repo_id = :r AND evidence ? 'completeness'"), r)
    if source != "relationships":
        db.execute(text("DELETE FROM relationships WHERE repo_id = :r"), r)
    if source in ("import_candidates", "call_candidates", "call_targets", "import_targets", "relationships"):
        # keep candidates only for the source under test
        if source != "import_candidates":
            db.execute(text("DELETE FROM reference_candidates WHERE repo_id = :r AND import_id IS NOT NULL"), r)
        if source != "call_candidates":
            db.execute(text("DELETE FROM reference_candidates WHERE repo_id = :r AND call_id IS NOT NULL"), r)
    if source != "import_targets":
        db.execute(text(_RESET_IMPORTS + (" AND resolution <> 'AMBIGUOUS'" if source == "import_candidates" else "")), r)
    if source not in ("call_targets", "call_candidates"):
        db.execute(text(_RESET_CALLS), r)
    elif source == "call_candidates":
        db.execute(text(_RESET_CALLS + " AND resolution <> 'AMBIGUOUS'"), r)
    elif source == "call_targets":
        db.execute(text(_RESET_CALLS + " AND resolution <> 'EXACT' AND resolution <> 'INFERRED'"), r)
    ids = dict((p, i) for p, i in db.execute(select(File.file_path, File.file_id).where(File.repo_id == repo)))
    deps = planner.load_dependencies(db, repo, snap.snapshot_id, ["python"]).deps
    assert ids[dst] in deps[ids[src]]
