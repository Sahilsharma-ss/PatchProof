"""Python name-based call resolution (R3; design doc 08, sections 4.5, 5, 6). Pure: no database."""
from __future__ import annotations

import json
import re

import pytest

from tests.unit.resolution.helpers import world


def sym(w, r):
    return w.sym(r)


# ---------------------------------------------------------------------------- lexical scopes (LEGB)

def test_a_local_definition_beats_a_module_one_and_a_closure_sees_its_enclosing_function(tmp_path):
    w = world(tmp_path, {"m.py": """
        def helper(): ...
        def outer():
            def helper(): ...
            def inner():
                return helper()
            helper()
            return inner
        def plain():
            helper()
    """})
    inner = w.call("m.py", "helper", line=5)
    assert (inner.status, sym(w, inner), inner.method) == ("EXACT", ("m.py", "outer.helper"), "enclosing_def")
    local = w.call("m.py", "helper", line=6)
    assert (sym(w, local), local.method) == (("m.py", "outer.helper"), "local_def")
    module = w.call("m.py", "helper", line=9)
    assert (sym(w, module), module.method) == (("m.py", "helper"), "module_def")


def test_a_class_body_is_visible_to_the_class_body_only(tmp_path):
    w = world(tmp_path, {"m.py": """
        def tool(): ...
        class A:
            def tool(self): ...
            x = tool()
            def m(self):
                return tool()
    """})
    assert sym(w, w.call("m.py", "tool", line=4)) == ("m.py", "A.tool")          # in the body: the class's own name
    assert sym(w, w.call("m.py", "tool", line=6)) == ("m.py", "tool")            # in a method: the module's


def test_parameters_loop_variables_with_and_except_names_shadow_outer_definitions(tmp_path):
    w = world(tmp_path, {"m.py": """
        def f(): ...
        def a(f):
            f()
        def b(items):
            for f in items:
                f()
        def c():
            with open("x") as f:
                f()
        def d():
            try:
                pass
            except Exception as f:
                f()
        def e():
            if (f := make()):
                f()
        def g():
            f()
    """})
    for line in (3, 6, 9, 14, 17):
        r = w.call("m.py", "f", line=line)
        assert (r.status, r.reason) == ("UNRESOLVED", "callable_value"), line
    assert sym(w, w.call("m.py", "f", line=19)) == ("m.py", "f")


def test_global_and_nonlocal_declarations_redirect_the_lookup(tmp_path):
    w = world(tmp_path, {"m.py": """
        def step(): ...
        def make():
            def step(): ...
            def run():
                nonlocal step
                return step()
            def run_global():
                global step
                return step()
            return run, run_global
    """})
    assert sym(w, w.call("m.py", "step", line=6)) == ("m.py", "make.step")
    assert sym(w, w.call("m.py", "step", line=9)) == ("m.py", "step")


def test_a_local_import_shadows_the_module_name(tmp_path):
    w = world(tmp_path, {"other.py": "def helper(): ...\n", "m.py": """
        def helper(): ...
        def f():
            from other import helper
            return helper()
        def g():
            return helper()
    """})
    assert sym(w, w.call("m.py", "helper", line=4)) == ("other.py", "helper")
    assert sym(w, w.call("m.py", "helper", line=6)) == ("m.py", "helper")


def test_definition_order_does_not_matter_but_recursion_works(tmp_path):
    w = world(tmp_path, {"m.py": "def early():\n    return late()\n\ndef late():\n    return late()\n"})
    assert sym(w, w.call("m.py", "late", nth=0)) == ("m.py", "late") and sym(w, w.call("m.py", "late", nth=1)) == ("m.py", "late")


def test_lambda_parameters_and_comprehension_variables_shadow_outer_names(tmp_path):
    w = world(tmp_path, {"m.py": """
        def target(): ...
        a = lambda target: target()
        b = lambda x: target()
        def c(items):
            return [target() for target in items]
        def d(items):
            return [target() for _ in items]
        def e(items):
            return {k: other() for k in items}
    """})
    assert w.call("m.py", "target", line=2).reason == "callable_value"
    assert sym(w, w.call("m.py", "target", line=3)) == ("m.py", "target")
    assert w.call("m.py", "target", line=5).reason == "callable_value"
    assert sym(w, w.call("m.py", "target", line=7)) == ("m.py", "target")
    assert w.call("m.py", "other").reason == "name_not_found"


def test_match_capture_shadows(tmp_path):
    w = world(tmp_path, {"m.py": "def real(): ...\ndef f(c):\n    match c:\n        case [real]:\n            return real()\n"})
    assert w.call("m.py", "real").reason == "callable_value"


# ---------------------------------------------------------------------------- builtins, unknown names, wildcards

def test_builtins_unbound_names_and_shadowed_builtins(tmp_path):
    w = world(tmp_path, {"m.py": "def len(x): ...\ndef f(xs):\n    len(xs)\n    print(xs)\n    nothing(xs)\n"})
    assert sym(w, w.call("m.py", "len")) == ("m.py", "len")                       # a definition shadows the builtin
    p = w.call("m.py", "print")
    assert (p.status, p.method, p.evidence["external"]["origin"], p.evidence["external"]["module"]) == ("EXTERNAL", "builtin", "builtin", "builtins")
    assert w.call("m.py", "nothing").reason == "name_not_found"


def test_internal_star_import_provides_names_external_star_makes_everything_unknown(tmp_path):
    w = world(tmp_path, {"p.py": "__all__ = ['a']\ndef a(): ...\ndef b(): ...\n",
                         "i.py": "from p import *\ndef f():\n    a()\n    b()\n    len([])\n",
                         "x.py": "from tkinter import *\ndef g():\n    Button()\n    len([])\n"})
    assert sym(w, w.call("i.py", "a")) == ("p.py", "a") and w.call("i.py", "a").method == "wildcard_import"
    assert w.call("i.py", "b").reason == "name_not_found"                           # not in __all__
    assert w.call("i.py", "len").status == "EXTERNAL"                               # an internal star cannot hide a builtin
    assert w.call("x.py", "Button").reason == "wildcard_unknown" and w.call("x.py", "len").reason == "wildcard_unknown"


def test_the_later_of_two_star_imports_wins(tmp_path):
    w = world(tmp_path, {"p1.py": "def a(): ...\n", "p2.py": "def a(): ...\n",
                         "m.py": "from p1 import *\nfrom p2 import *\ndef f():\n    a()\n"})
    r = w.call("m.py", "a")
    assert (r.status, sym(w, r)) == ("EXACT", ("p2.py", "a")) and "star_order" in r.evidence["caveats"]


# ---------------------------------------------------------------------------- rebinding and ambiguity

def test_conditional_definitions_are_ambiguous_and_rebinding_is_not_resolved(tmp_path):
    w = world(tmp_path, {"m.py": """
        import sys
        if sys.platform == "x":
            def sep(): ...
        else:
            def sep(): ...
        def h(): ...
        h = wrap(h)
        def run(): ...
        def other(): ...
        def install():
            global run
            run = other
        def use():
            sep()
            h()
            run()
    """})
    amb = w.call("m.py", "sep")
    assert (amb.status, amb.reason, amb.candidate_count, amb.target_symbol_id) == ("AMBIGUOUS", "conditional_definitions", 2, None)
    assert w.call("m.py", "h").reason == "rebound" and w.call("m.py", "run").reason == "rebound"


# ---------------------------------------------------------------------------- imports and modules

def test_from_imports_aliases_constructors_and_module_attributes(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "", "pkg/core.py": "class Engine: ...\ndef compute(): ...\n",
                         "app.py": "import pkg.core as core\nfrom pkg.core import compute as c, Engine\nimport pkg.core\n"
                                   "def main():\n    core.compute()\n    c()\n    Engine()\n    core.Engine()\n    pkg.core.compute()\n"})
    a = w.call("app.py", "core.compute")
    assert (a.status, sym(w, a), a.method) == ("EXACT", ("pkg/core.py", "compute"), "module_attr")
    b = w.call("app.py", "c")
    assert (b.status, sym(w, b), b.method) == ("EXACT", ("pkg/core.py", "compute"), "import_from")
    for expr in ("Engine", "core.Engine"):
        e = w.call("app.py", expr)
        assert (e.status, sym(w, e), e.method) == ("EXACT", ("pkg/core.py", "Engine"), "constructor")
    assert sym(w, w.call("app.py", "pkg.core.compute")) == ("pkg/core.py", "compute")
    assert all(r.target_file_id is None for r in w.call_results.values())          # a call links to a symbol only


def test_external_attribute_chains_keep_their_origin(tmp_path):
    w = world(tmp_path, {"app.py": "import os.path\nimport numpy as np\nfrom collections import OrderedDict\n"
                                   "def f():\n    os.path.join('a')\n    np.linalg.norm(1)\n    OrderedDict()\n"})
    for expr, qual, origin in (("os.path.join", "os.path.join", "stdlib"), ("np.linalg.norm", "numpy.linalg.norm", "third_party"),
                               ("OrderedDict", "collections.OrderedDict", "stdlib")):
        r = w.call("app.py", expr)
        assert (r.status, r.method, r.evidence["external"]["qualname"], r.evidence["external"]["origin"]) == ("EXTERNAL", origin, qual, origin)


def test_a_module_found_under_several_roots_makes_its_members_ambiguous(tmp_path):
    w = world(tmp_path, {"src/utils.py": "def u(): ...\n", "lib/utils.py": "def u(): ...\n",
                         "lib/only.py": "def solo(): ...\n", "src/other.py": "def solo(): ...\n",
                         "scripts/go.py": "import utils\nfrom utils import u\ndef f():\n    utils.u()\n    u()\n    utils.nope()\n"})
    for expr in ("utils.u", "u"):
        r = w.call("scripts/go.py", expr)
        assert (r.status, r.reason, r.candidate_count) == ("AMBIGUOUS", "multiple_roots", 2), expr
        assert sorted(sym(w, type("R", (), {"target_symbol_id": c.symbol_id})) for c in r.candidates) == \
            [("lib/utils.py", "u"), ("src/utils.py", "u")]
    assert w.call("scripts/go.py", "utils.nope").reason == "member_not_found"


def test_only_one_of_several_modules_providing_the_member_is_inferred(tmp_path):
    w = world(tmp_path, {"src/utils.py": "def u(): ...\n", "lib/utils.py": "def other(): ...\n",
                         "scripts/go.py": "import utils\ndef f():\n    utils.u()\n"})
    r = w.call("scripts/go.py", "utils.u")
    assert (r.status, sym(w, r)) == ("INFERRED", ("src/utils.py", "u")) and "one_of_several_modules_provides_it" in r.evidence["caveats"]


def test_submodule_attribute_is_exact_only_if_the_file_imports_it(tmp_path):
    w = world(tmp_path, {"pkgx/__init__.py": "", "pkgx/sub.py": "def leaf(): ...\n",
                         "a.py": "import pkgx.sub\ndef f():\n    pkgx.sub.leaf()\n",
                         "b.py": "import pkgx\ndef f():\n    pkgx.sub.leaf()\n"})
    assert w.call("a.py", "pkgx.sub.leaf").status == "EXACT"
    r = w.call("b.py", "pkgx.sub.leaf")
    assert (r.status, sym(w, r)) == ("INFERRED", ("pkgx/sub.py", "leaf")) and "submodule_attribute" in r.evidence["caveats"]


def test_names_bound_by_failed_imports_are_import_unresolved_and_keep_the_reason_in_evidence(tmp_path):
    w = world(tmp_path, {"m.py": "def x(): ...\n", "app.py": "from m import missing\nfrom . import y\ndef f():\n    missing()\n    y()\n"})
    r = w.call("app.py", "missing")
    assert (r.status, r.reason) == ("UNRESOLVED", "import_unresolved")
    assert {"k": "import_failed", "reason": "member_not_found"} in r.evidence["steps"]
    assert w.call("app.py", "y").reason == "import_unresolved"


def test_calling_a_module_or_a_variable_member_is_not_a_link(tmp_path):
    w = world(tmp_path, {"cfg.py": "DEBUG = 1\n", "app.py": "import cfg\nfrom cfg import DEBUG\ndef f():\n    cfg()\n    DEBUG()\n    cfg.DEBUG()\n"})
    assert w.call("app.py", "cfg").reason == "unsupported_construct"
    assert w.call("app.py", "DEBUG").reason == "callable_value" and w.call("app.py", "cfg.DEBUG").reason == "callable_value"


# ---------------------------------------------------------------------------- aliases and decorators

def test_alias_assignments_are_inferred_and_cycles_are_cut(tmp_path):
    w = world(tmp_path, {"m.py": """
        import os
        def real(): ...
        alias = real
        join = os.path.join
        a = b
        b = a
        def f(p):
            alias()
            join("x")
            a()
            q = p
            q()
            r = real()
            r()
    """})
    al = w.call("m.py", "alias")
    assert (al.status, sym(w, al), al.method) == ("INFERRED", ("m.py", "real"), "alias_assignment") and "alias_assignment" in al.evidence["caveats"]
    assert w.call("m.py", "join").status == "EXTERNAL"
    assert w.call("m.py", "a").status == "UNRESOLVED"
    assert w.call("m.py", "q").reason == "callable_value" and w.call("m.py", "r").reason == "callable_value"


def test_unknown_decorators_cap_at_inferred_known_ones_do_not(tmp_path):
    w = world(tmp_path, {"m.py": """
        import functools
        @functools.lru_cache(maxsize=1)
        def cached(): ...
        @app.route("/")
        def view(): ...
        @traced
        class C: ...
        def f():
            cached()
            view()
            C()
    """})
    assert w.call("m.py", "cached").status == "EXACT"
    v = w.call("m.py", "view")
    assert (v.status, sym(w, v)) == ("INFERRED", ("m.py", "view")) and "decorated:route" in v.evidence["caveats"]
    c = w.call("m.py", "C")
    assert (c.status, c.method) == ("INFERRED", "constructor") and "decorated:traced" in c.evidence["caveats"]


# ---------------------------------------------------------------------------- receivers that need types (R4/R5): never guessed

def test_receivers_that_need_types_or_classes_are_unresolved_not_guessed(tmp_path):
    w = world(tmp_path, {"m.py": """
        class Helper:
            def assist(self): ...
        class Engine:
            def go(self):
                self.assist()
                self.helper.assist()
                super().go()
        def use(x, y: Helper):
            x.assist()
            y.assist()
            e = Helper()
            e.assist()
            make().assist()
            Helper.assist(e)
            "a".join(x)
            x[0].assist()
    """})
    expect = {("self.assist", 0): "unsupported_construct", ("self.helper.assist", 0): "unsupported_construct",
              ("super().go", 0): "unsupported_construct", ("x.assist", 0): "untyped_receiver",
              ("y.assist", 0): "untyped_receiver", ("e.assist", 0): "untyped_receiver",
              ("make().assist", 0): "untyped_receiver", ("Helper.assist", 0): "unsupported_construct",
              ("'a'.join", 0): "untyped_receiver", ("x[0].assist", 0): "untyped_receiver"}
    for (expr, n), reason in expect.items():
        r = w.call("m.py", expr, nth=n)
        assert (r.status, r.reason) == ("UNRESOLVED", reason), expr


def test_dynamic_callees_are_unresolved(tmp_path):
    w = world(tmp_path, {"m.py": "def f(table, k):\n    table[k]()\n    factory()()\n    getattr(f, k)()\n"})
    assert w.call("m.py", "table[k]").reason == "dynamic_callee"
    assert w.call("m.py", "getattr(f, k)").reason == "dynamic_callee"


# ---------------------------------------------------------------------------- incomplete files

def test_a_partial_source_file_caps_links_and_distrusts_negative_results(tmp_path):
    w = world(tmp_path, {"m.py": "def known(): ...\n\nx = = 1\n\ndef f():\n    known()\n    print(1)\n    lost()\n"})
    assert w.view.files_by_path["m.py"].parse_status == "PARTIAL"
    k = w.call("m.py", "known")
    assert (k.status, sym(w, k)) == ("INFERRED", ("m.py", "known")) and "partial_file" in k.evidence["caveats"]
    assert w.call("m.py", "print").reason == "partial_file"           # the dropped line might have shadowed it
    assert w.call("m.py", "lost").reason == "partial_file"


def test_a_target_in_a_partial_file_is_only_inferred_and_a_failed_module_gives_nothing(tmp_path):
    w = world(tmp_path, {"broken.py": "def thing(): ...\n\nx = = 1\n", "dead.py": "<<<<<<< HEAD\ndef gone():\n=======\n>>>>>>> b\n",
                         "u.py": "from broken import thing\nimport dead\ndef f():\n    thing()\n    dead.gone()\n"})
    t = w.call("u.py", "thing")
    assert (t.status, sym(w, t)) == ("INFERRED", ("broken.py", "thing"))
    assert w.call("u.py", "dead.gone").reason == "module_failed"


# ---------------------------------------------------------------------------- evidence, contract, stability

def test_evidence_names_the_call_the_scope_and_the_target_and_is_small_and_id_free(tmp_path):
    w = world(tmp_path, {"pkg/__init__.py": "from .core import Engine\n", "pkg/core.py": "class Engine: ...\n",
                         "app.py": "from pkg import Engine\ndef f():\n    Engine()\n"})
    r = w.call("app.py", "Engine")
    ev = r.evidence
    assert ev["steps"][0] == {"k": "call", "file": "app.py", "line": 3, "expr": "Engine"}
    assert any(s["k"] == "scope" and s["via"] == "import" for s in ev["steps"])
    assert ev["target_key"] == {"path": "pkg/core.py", "qualified_name": "Engine"}
    assert "pkg/core.py" in ev["completeness"]["consulted"] and "app.py" in ev["completeness"]["consulted"]
    text = json.dumps(ev, sort_keys=True)
    assert len(text) <= 2048 and not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", text)


def test_every_call_result_satisfies_the_contract(tmp_path):
    w = world(tmp_path, {"m.py": "import os\nclass A:\n    def m(self):\n        self.x()\n        os.getcwd()\n        len([])\n        nope()\n"})
    assert len(w.call_results) == 4
    for r in w.call_results.values():
        assert (r.status in ("EXACT", "INFERRED")) == (r.target_symbol_id is not None) and r.target_file_id is None
        assert r.evidence["steps"][0]["k"] == "call" and r.evidence["method"] == r.method


def test_unrelated_same_named_definitions_never_change_a_resolution(tmp_path):
    base = {"a.py": "def helper(): ...\n", "app.py": "from a import helper\ndef f():\n    helper()\n    other()\n"}
    before = world(tmp_path / "1", base)
    after = world(tmp_path / "2", {**base, "z/helper.py": "def helper(): ...\ndef other(): ...\n", "y.py": "def other(): ...\n"})
    for expr in ("helper", "other"):
        x, y = before.call("app.py", expr), after.call("app.py", expr)
        assert (x.status, x.reason, x.evidence) == (y.status, y.reason, y.evidence), expr
    assert before.call("app.py", "other").reason == "name_not_found"        # same name elsewhere is not a binding here


def test_a_nearer_shadowing_binding_changes_only_the_affected_call(tmp_path):
    base = "def helper(): ...\ndef f():\n    helper()\ndef g():\n    helper()\n"
    plain = world(tmp_path / "1", {"m.py": base})
    shadow = world(tmp_path / "2", {"m.py": base.replace("def f():\n", "def f():\n    def helper(): ...\n")})
    assert sym(plain, plain.call("m.py", "helper", nth=0)) == ("m.py", "helper")
    assert sym(shadow, shadow.call("m.py", "helper", nth=0)) == ("m.py", "f.helper")
    assert sym(shadow, shadow.call("m.py", "helper", nth=1)) == ("m.py", "helper")       # g is untouched
