"""Python import resolution rules (design doc 08, sections 4.2-4.3, 5, 6). Pure: no database."""
from __future__ import annotations

import json
import re
import uuid

import pytest

from app.resolution.python.modules import ModuleIndex
from app.resolution.types import Candidate, EvidenceBuilder, Resolution
from tests.unit.resolution.helpers import world


# ---------------------------------------------------------------------------- module index

def test_roots_are_the_repo_root_and_every_files_package_base(tmp_path):
    w = world(tmp_path, {"top.py": "", "pkg/__init__.py": "", "pkg/a.py": "", "src/lib/__init__.py": "",
                         "src/lib/b.py": "", "scripts/run.py": ""})
    idx = ModuleIndex(w.view)
    assert idx.roots == ("", "scripts", "src")
    assert idx.base_of("pkg/a.py") == "" and idx.base_of("src/lib/b.py") == "src" and idx.base_of("scripts/run.py") == "scripts"


def test_names_are_computed_per_root_and_from_paths_only(tmp_path):
    w = world(tmp_path, {"src/lib/__init__.py": "", "src/lib/b.py": ""})
    idx = ModuleIndex(w.view)
    assert [e.path for e in idx.lookup("lib.b")] == ["src/lib/b.py"]
    assert [e.path for e in idx.lookup("src.lib.b")] == ["src/lib/b.py"]      # also reachable from the repo root
    assert idx.lookup("lib")[0].is_package


def test_package_beats_module_and_py_beats_pyi_in_one_root(tmp_path):
    w = world(tmp_path, {"m.py": "", "m/__init__.py": "", "n.py": "", "n.pyi": "", "o.pyi": ""})
    idx = ModuleIndex(w.view)
    assert idx.in_root("", "m").path == "m/__init__.py"
    assert idx.in_root("", "n").path == "n.py"
    assert idx.in_root("", "o").is_stub


def test_names_that_cannot_be_imported_are_skipped(tmp_path):
    w = world(tmp_path, {"my-dir/x.py": "", "ok/y.py": "", "1bad.py": ""})
    idx = ModuleIndex(w.view)
    assert idx.lookup("my-dir.x") == [] and idx.lookup("1bad") == [] and idx.lookup("ok.y")


def test_directories_without_init_are_namespace_packages(tmp_path):
    w = world(tmp_path, {"ns/sub/m.py": ""})
    idx = ModuleIndex(w.view)
    assert "ns" in idx.namespaces[""] and "ns.sub" in idx.namespaces[""]
    assert idx.is_internal_top("ns")


# ---------------------------------------------------------------------------- plain imports

def test_internal_stdlib_and_third_party(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "", "pkg/core.py": "", "app.py": "import pkg.core\nimport os.path\nimport numpy\n"})
    r = w.imp("app.py", "pkg.core")
    assert (r.status, w.path(r), r.method) == ("EXACT", "pkg/core.py", "import_module")
    r = w.imp("app.py", "os.path")
    assert r.status == "EXTERNAL" and r.evidence["external"]["origin"] == "stdlib" and r.target_file_id is None
    assert r.evidence["external"]["python"]                                  # the stdlib list's Python version is recorded
    assert w.imp("app.py", "numpy").evidence["external"]["origin"] == "third_party"


def test_missing_submodule_of_an_internal_package_is_not_external(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "", "app.py": "import pkg.nothing\n"})
    r = w.imp("app.py", "pkg.nothing")
    assert (r.status, r.reason) == ("UNRESOLVED", "module_not_found")


def test_namespace_package_has_no_file_to_link(tmp_path):
    w = world(tmp_path, {"ns/m.py": "", "app.py": "import ns\nimport ns.m\n"})
    assert w.imp("app.py", "ns").reason == "namespace_package"
    assert w.path(w.imp("app.py", "ns.m")) == "ns/m.py"


def test_internal_module_shadowing_a_stdlib_name_is_only_inferred(tmp_path):
    w = world(tmp_path, {"json.py": "def dumps(): ...\n", "app.py": "import json\n"})
    r = w.imp("app.py", "json")
    assert (r.status, w.path(r)) == ("INFERRED", "json.py") and "shadows_stdlib" in r.evidence["caveats"]


def test_stub_only_module_is_inferred(tmp_path):
    w = world(tmp_path, {"lib.pyi": "def f() -> int: ...\n", "app.py": "import lib\n"})
    r = w.imp("app.py", "lib")
    assert (r.status, w.path(r)) == ("INFERRED", "lib.pyi") and "stub_only" in r.evidence["caveats"]


def test_several_roots_are_ambiguous_unless_the_importers_own_root_has_it(tmp_path):
    files = {"src/utils.py": "", "lib/utils.py": "", "scripts/go.py": "import utils\n", "src/m.py": "import utils\n"}
    w = world(tmp_path, files)
    amb = w.imp("scripts/go.py", "utils")
    assert (amb.status, amb.reason, amb.candidate_count) == ("AMBIGUOUS", "multiple_roots", 2)
    assert w.cands(amb) == [("lib/utils.py",), ("src/utils.py",)] and amb.target_file_id is None
    own = w.imp("src/m.py", "utils")
    assert (own.status, w.path(own)) == ("INFERRED", "src/utils.py") and "own_root" in own.evidence["caveats"]


# ---------------------------------------------------------------------------- relative imports

REL = {"top/__init__.py": "", "top/a.py": "", "top/sub/__init__.py": "", "top/sub/c.py": "", "top/b.py": ""}


def test_relative_levels_follow_the_package_not_the_directory_guess(tmp_path):
    w = world(tmp_path, {**REL, "top/sub/d.py": "from . import c\nfrom .c import X\nfrom .. import b\nfrom ..a import Y\n"})
    assert w.path(w.imp("top/sub/d.py", ".", "c")) == "top/sub/c.py"
    assert w.path(w.imp("top/sub/d.py", "..", "b")) == "top/b.py"
    assert w.imp("top/sub/d.py", ".c", "X").reason == "member_not_found"        # c.py has no X: resolved, not guessed
    assert w.imp("top/sub/d.py", "..a", "Y").reason == "member_not_found"


def test_relative_import_beyond_the_top_package(tmp_path):
    w = world(tmp_path, {**REL, "top/e.py": "from .. import x\nfrom ... import y\n"})
    assert w.imp("top/e.py", "..", "x").reason == "relative_beyond_root"
    assert w.imp("top/e.py", "...", "y").reason == "relative_beyond_root"


def test_relative_import_in_a_script_has_no_parent_package(tmp_path):
    w = world(tmp_path, {"solo.py": "from . import x\n"})
    assert w.imp("solo.py", ".", "x").reason == "relative_beyond_root"


def test_relative_import_of_a_missing_module(tmp_path):
    w = world(tmp_path, {**REL, "top/e.py": "from .nothing import x\n"})
    assert w.imp("top/e.py", ".nothing", "x").reason == "module_not_found"


def test_relative_import_in_a_namespace_package_falls_back_and_is_inferred(tmp_path):
    w = world(tmp_path, {"ns/a.py": "from . import b\n", "ns/b.py": ""})
    r = w.imp("ns/a.py", ".", "b")
    assert (r.status, w.path(r)) == ("INFERRED", "ns/b.py") and "namespace_fallback" in r.evidence["caveats"]


def test_from_package_import_self_does_not_resolve_to_itself(tmp_path):
    """`from . import b` inside pkg/__init__.py must find the submodule, not the statement's own binding."""
    w = world(tmp_path, {"pkg/__init__.py": "from . import b\n", "pkg/b.py": ""})
    assert w.path(w.imp("pkg/__init__.py", ".", "b")) == "pkg/b.py"


# ---------------------------------------------------------------------------- from-import members

def test_member_kinds(tmp_path):
    w = world(tmp_path, {"m.py": "K = 1\ndef f(): ...\nclass C: ...\n",
                         "app.py": "from m import f, C, K, missing\n"})
    f = w.imp("app.py", "m", "f")
    assert (f.status, w.path(f), w.path(f, "sym")) == ("EXACT", "m.py", ("m.py", "f"))
    assert w.path(w.imp("app.py", "m", "C"), "sym") == ("m.py", "C")
    k = w.imp("app.py", "m", "K")
    assert (k.status, k.target_symbol_id, w.path(k)) == ("EXACT", None, "m.py") and "member_is_variable" in k.evidence["caveats"]
    assert w.imp("app.py", "m", "missing").reason == "member_not_found"


def test_a_member_wins_over_a_submodule_of_the_same_name(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "def util(): ...\n", "pkg/util.py": "", "app.py": "from pkg import util\n"})
    assert w.path(w.imp("app.py", "pkg", "util"), "sym") == ("pkg/__init__.py", "util")


def test_from_import_of_a_submodule(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "", "pkg/util.py": "", "app.py": "from pkg import util\n"})
    r = w.imp("app.py", "pkg", "util")
    assert (r.status, w.path(r), r.target_symbol_id, r.method) == ("EXACT", "pkg/util.py", None, "from_submodule")


def test_from_import_in_a_namespace_package_only_finds_submodules(tmp_path):
    w = world(tmp_path, {"ns/m.py": "", "app.py": "from ns import m, nope\n"})
    assert w.path(w.imp("app.py", "ns", "m")) == "ns/m.py"
    assert w.imp("app.py", "ns", "nope").reason == "member_not_found"


def test_external_from_import_records_the_qualified_name(tmp_path):
    w = world(tmp_path, {"app.py": "from collections import OrderedDict\n"})
    r = w.imp("app.py", "collections", "OrderedDict")
    assert r.status == "EXTERNAL" and r.evidence["external"]["qualname"] == "collections.OrderedDict"


# ---------------------------------------------------------------------------- re-exports

def test_reexport_chain_ends_at_the_definition(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "from .core import Engine\n", "pkg/core.py": "class Engine: ...\n",
                         "app.py": "from pkg import Engine\n"})
    r = w.imp("app.py", "pkg", "Engine")
    assert (r.status, w.path(r, "sym"), r.method) == ("EXACT", ("pkg/core.py", "Engine"), "from_reexport")
    assert any(s["k"] == "reexport" for s in r.evidence["steps"])


def test_reexport_of_an_alias(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "from .core import Engine as E\n", "pkg/core.py": "class Engine: ...\n",
                         "app.py": "from pkg import E\n"})
    assert w.path(w.imp("app.py", "pkg", "E"), "sym") == ("pkg/core.py", "Engine")


def test_plain_dotted_import_binds_the_package_not_the_submodule(tmp_path):
    w = world(tmp_path, {"a/__init__.py": "", "a/b.py": "", "m.py": "import a.b\n", "app.py": "from m import a\n"})
    r = w.imp("app.py", "m", "a")
    assert (r.status, w.path(r)) == ("EXACT", "a/__init__.py")


def test_reexport_of_an_external_name_is_external(tmp_path):
    w = world(tmp_path, {"m.py": "import numpy as np\n", "app.py": "from m import np\n"})
    r = w.imp("app.py", "m", "np")
    assert r.status == "EXTERNAL" and r.evidence["external"]["origin"] == "third_party"


def test_circular_reexports_end_unresolved_without_looping(tmp_path):
    w = world(tmp_path, {"a.py": "from b import x\n", "b.py": "from a import x\n"})
    assert w.imp("a.py", "b", "x").status == "UNRESOLVED" and w.imp("b.py", "a", "x").status == "UNRESOLVED"


def test_a_long_reexport_chain_hits_the_depth_limit(tmp_path):
    files = {f"m{i}.py": f"from m{i + 1} import f\n" for i in range(12)}
    files["m12.py"] = "def f(): ...\n"
    files["app.py"] = "from m0 import f\n"
    w = world(tmp_path, files)
    assert w.imp("app.py", "m0", "f").status == "UNRESOLVED"          # 13 hops: beyond the limit of 8
    assert w.imp("m11.py", "m12", "f").status == "EXACT"
    assert w.imp("m3.py", "m4", "f").status == "UNRESOLVED"           # chain of 9 nodes
    assert w.imp("m4.py", "m5", "f").status == "EXACT"                # chain of 8 nodes: at the limit


def test_results_do_not_depend_on_the_order_imports_are_resolved_in(tmp_path):
    """A cut-short (cycle / depth-limit) result must not leak into the memo of other imports."""
    files = {f"m{i}.py": f"from m{i + 1} import f\n" for i in range(12)}
    files.update({"m12.py": "def f(): ...\n", "app.py": "from m0 import f\n",
                  "ca.py": "from cb import x\n", "cb.py": "from ca import x\n", "use.py": "from ca import x\n"})
    w = world(tmp_path, files)
    order = sorted(w.view.imports.values(), key=lambda i: (w.view.path_of(i.file_id), i.line or 0))
    reference = {i.import_id: w.resolver.imports.resolve(i) for i in order}
    for ordering in (list(reversed(order)), order[len(order) // 2:] + order[:len(order) // 2]):
        fresh = type(w.resolver.imports)(w.view)                      # new resolver, new memo
        for i in ordering:
            got, want = fresh.resolve(i), reference[i.import_id]
            assert (got.status, got.reason, got.target_file_id, got.target_symbol_id, got.evidence) == \
                   (want.status, want.reason, want.target_file_id, want.target_symbol_id, want.evidence)


# ---------------------------------------------------------------------------- rebinding and ambiguity

def test_conditional_definitions_are_ambiguous_with_both_candidates(tmp_path):
    w = world(tmp_path, {"m.py": "import sys\nif sys.platform == 'x':\n    def sep(): ...\nelse:\n    def sep(): ...\n",
                         "app.py": "from m import sep\n"})
    r = w.imp("app.py", "m", "sep")
    assert (r.status, r.reason, r.target_symbol_id) == ("AMBIGUOUS", "conditional_definitions", None)
    assert [(p, q, line) for p, q, line in w.cands(r)] == [("m.py", "sep", 3), ("m.py", "sep", 5)]


def test_a_name_rebound_by_a_global_write_is_not_linked(tmp_path):
    w = world(tmp_path, {"m.py": "def handler(): ...\ndef other(): ...\ndef install():\n    global handler\n    handler = other\n",
                         "app.py": "from m import handler\n"})
    r = w.imp("app.py", "m", "handler")
    assert (r.status, r.reason) == ("UNRESOLVED", "rebound")


def test_definition_plus_assignment_is_rebound(tmp_path):
    w = world(tmp_path, {"m.py": "def f(): ...\nf = wrap(f)\n", "app.py": "from m import f\n"})
    assert w.imp("app.py", "m", "f").reason == "rebound"


def test_equal_fallback_imports_collapse_to_one_result(tmp_path):
    w = world(tmp_path, {"j.py": "X = 1\n", "m.py": "try:\n    import j\nexcept ImportError:\n    import j\n",
                         "app.py": "from m import j\n"})
    r = w.imp("app.py", "m", "j")
    assert (r.status, w.path(r)) == ("EXACT", "j.py") and "multiple_equal_bindings" in r.evidence["caveats"]


def test_different_fallback_providers_are_ambiguous(tmp_path):
    w = world(tmp_path, {"p.py": "", "q.py": "", "m.py": "try:\n    import p as impl\nexcept ImportError:\n    import q as impl\n",
                         "app.py": "from m import impl\n"})
    r = w.imp("app.py", "m", "impl")
    assert (r.status, r.reason) == ("AMBIGUOUS", "multiple_providers") and w.cands(r) == [("p.py",), ("q.py",)]


def test_type_checking_and_function_local_imports_are_not_module_attributes(tmp_path):
    w = world(tmp_path, {"t.py": "class T: ...\n",
                         "m.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from t import T\n"
                                 "def f():\n    import t\n",
                         "app.py": "from m import T, t\n"})
    assert w.imp("app.py", "m", "T").reason == "member_not_found"
    assert w.imp("app.py", "m", "t").reason == "member_not_found"
    assert "type_checking_only" in w.imp("m.py", "t", "T").evidence["caveats"]


# ---------------------------------------------------------------------------- wildcard imports

def test_star_import_links_the_module_and_names_come_from_it(tmp_path):
    w = world(tmp_path, {"p.py": "def a(): ...\ndef _hidden(): ...\n", "mid.py": "from p import *\n",
                         "app.py": "from mid import a, _hidden\n"})
    assert w.path(w.imp("mid.py", "p", "*")) == "p.py"
    assert w.path(w.imp("app.py", "mid", "a"), "sym") == ("p.py", "a") and w.imp("app.py", "mid", "a").method == "from_star"
    assert w.imp("app.py", "mid", "_hidden").reason == "member_not_found"          # underscore names are not starred


def test_all_restricts_the_star_names(tmp_path):
    w = world(tmp_path, {"p.py": "__all__ = ['a']\ndef a(): ...\ndef b(): ...\n", "mid.py": "from p import *\n",
                         "app.py": "from mid import a, b\n"})
    assert w.imp("app.py", "mid", "a").status == "EXACT" and w.imp("app.py", "mid", "b").reason == "member_not_found"


def test_later_star_import_wins(tmp_path):
    w = world(tmp_path, {"p1.py": "def a(): ...\n", "p2.py": "def a(): ...\n",
                         "mid.py": "from p1 import *\nfrom p2 import *\n", "app.py": "from mid import a\n"})
    r = w.imp("app.py", "mid", "a")
    assert (r.status, w.path(r, "sym")) == ("EXACT", ("p2.py", "a")) and "star_order" in r.evidence["caveats"]


def test_conditional_star_providers_are_ambiguous(tmp_path):
    w = world(tmp_path, {"p1.py": "def a(): ...\n", "p2.py": "def a(): ...\n",
                         "mid.py": "try:\n    from p1 import *\nexcept ImportError:\n    from p2 import *\n",
                         "app.py": "from mid import a\n"})
    assert w.imp("app.py", "mid", "a").reason == "multiple_providers"


def test_external_star_import_makes_other_names_unknown(tmp_path):
    w = world(tmp_path, {"mid.py": "from tkinter import *\ndef own(): ...\n", "app.py": "from mid import Button, own\n"})
    r = w.imp("app.py", "mid", "Button")
    assert (r.status, r.reason) == ("UNRESOLVED", "wildcard_unknown")
    assert w.imp("app.py", "mid", "own").status == "EXACT"       # a name the module itself defines is still proven


# ---------------------------------------------------------------------------- incomplete files

BROKEN = "def thing():\n    return 1\n\nx = = 5\n\ndef other():\n    return 2\n"
DEAD = "<<<<<<< HEAD\ndef gone():\n=======\n>>>>>>> branch\n"


def test_member_found_in_a_partial_file_is_only_inferred_and_a_missing_one_is_unresolved(tmp_path):
    w = world(tmp_path, {"broken.py": BROKEN, "app.py": "from broken import thing, nope\nimport broken\n"})
    assert w.view.files_by_path["broken.py"].parse_status == "PARTIAL"
    r = w.imp("app.py", "broken", "thing")
    assert (r.status, w.path(r, "sym")) == ("INFERRED", ("broken.py", "thing")) and "partial_file" in r.evidence["caveats"]
    assert w.imp("app.py", "broken", "nope").reason == "module_incomplete"
    assert w.imp("app.py", "broken").status == "INFERRED"


def test_failed_file_gives_no_member_but_the_module_still_exists(tmp_path):
    w = world(tmp_path, {"dead.py": DEAD, "app.py": "from dead import gone\nimport dead\n"})
    assert w.view.files_by_path["dead.py"].parse_status == "FAILED"
    assert w.imp("app.py", "dead", "gone").reason == "module_failed"
    r = w.imp("app.py", "dead")
    assert (r.status, w.path(r)) == ("INFERRED", "dead.py") and "failed_file" in r.evidence["caveats"]


def test_failed_file_is_not_mistaken_for_an_external_module(tmp_path):
    w = world(tmp_path, {"dead.py": DEAD, "app.py": "import dead\n"})
    assert w.imp("app.py", "dead").status != "EXTERNAL"


# ---------------------------------------------------------------------------- evidence and determinism

def test_evidence_is_deterministic_small_and_free_of_ids(tmp_path):
    files = {"pkg/__init__.py": "from .core import Engine\n", "pkg/core.py": "class Engine: ...\n", "app.py": "from pkg import Engine\nimport os\n"}
    a, b = world(tmp_path / "x", files), world(tmp_path / "y", files)
    uuid_re = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-")
    for (_, ra), (_, rb) in zip(sorted(a.results.items(), key=lambda kv: str(a.view.imports[kv[0]].line)),
                                 sorted(b.results.items(), key=lambda kv: str(b.view.imports[kv[0]].line))):
        assert ra.evidence == rb.evidence                          # new ids, same evidence
        text = json.dumps(ra.evidence, sort_keys=True)
        assert len(text) <= 2048 and not uuid_re.search(text)
        assert ra.evidence["v"] == 1 and ra.evidence["method"] == ra.method and "completeness" in ra.evidence


def test_every_result_satisfies_the_resolution_contract(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "", "pkg/a.py": "def f(): ...\n", "src/utils.py": "", "lib/utils.py": "",
                         "dead.py": DEAD, "app.py": "import pkg.a\nimport utils\nimport dead\nimport os\nfrom pkg.a import f, g\nfrom . import z\n"})
    assert len(w.results) == 7
    for r in w.results.values():
        assert r.status in ("EXACT", "INFERRED", "AMBIGUOUS", "EXTERNAL", "UNRESOLVED")
        assert (r.status in ("EXACT", "INFERRED")) == (r.target_file_id is not None or r.target_symbol_id is not None)
        assert r.evidence["steps"] and r.evidence["steps"][0]["k"] == "import"


def test_adding_an_unrelated_module_with_the_same_member_name_changes_nothing(tmp_path):
    base = {"a.py": "def helper(): ...\n", "app.py": "from a import helper\nimport a\n"}
    before = world(tmp_path / "1", base)
    after = world(tmp_path / "2", {**base, "other/zzz.py": "def helper(): ...\n", "b.py": "def helper(): ...\n"})
    for key in (("app.py", "a", "helper"), ("app.py", "a", None)):
        x, y = before.imp(*key), after.imp(*key)
        assert (x.status, before.path(x), x.evidence) == (y.status, after.path(y), y.evidence)


# ---------------------------------------------------------------------------- the types themselves

def test_resolution_validates_its_own_contract():
    ev = {"v": 1, "method": "m"}
    t = uuid.uuid4()
    Resolution("EXACT", "m", ev, target_file_id=t)
    Resolution("EXTERNAL", "m", ev)
    Resolution("UNRESOLVED", "m", ev, reason="rebound")
    bad = [
        lambda: Resolution("EXACT", "m", ev),                                         # link without target
        lambda: Resolution("UNRESOLVED", "m", ev, reason="rebound", target_file_id=t),  # target on a non-link
        lambda: Resolution("UNRESOLVED", "m", ev),                                    # no reason
        lambda: Resolution("UNRESOLVED", "m", ev, reason="because"),                  # reason outside the vocabulary
        lambda: Resolution("PENDING", "m", ev),                                       # not an attempted status
        lambda: Resolution("AMBIGUOUS", "m", ev, reason="multiple_roots", candidates=(Candidate(file_id=t),), candidate_count=1),
        lambda: Resolution("EXTERNAL", "m", ev, candidates=(Candidate(file_id=t),)),
        lambda: Resolution("EXACT", "other", ev, target_file_id=t),                   # evidence method mismatch
        lambda: Resolution("EXACT", "m", {"v": 1, "method": "m", "x": "y" * 3000}, target_file_id=t),
    ]
    for make in bad:
        with pytest.raises(ValueError):
            make()
    with pytest.raises(ValueError):
        Candidate()
    with pytest.raises(ValueError):
        Candidate(file_id=t, symbol_id=t)


def test_evidence_builder_truncates_and_downgrades():
    ev = EvidenceBuilder("m")
    for i in range(40):
        ev.step("s", n=i, pad="x" * 40)
    doc = ev.build()
    assert len(json.dumps(doc, separators=(",", ":"))) <= 2048 and doc["steps"][-1]["k"] == "truncated"
    assert ev.status_if_linked() == "EXACT"
    ev.downgrade("partial_file")
    assert ev.status_if_linked() == "INFERRED" and "partial_file" in ev.build()["caveats"]
    ev.consulted("a.py", "PARTIAL").consulted("a.py", "PARSED").consulted("b.py")
    assert ev.consulted_statuses() == {"PARTIAL", "PARSED"} and ev.build()["completeness"]["incomplete"] == ["a.py"]
