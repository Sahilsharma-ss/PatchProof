"""Static receiver types (R5): annotations, assignments, return annotations, attributes, unions. Pure."""
from __future__ import annotations

import json
import re
import textwrap

import pytest

from tests.unit.resolution.helpers import world

MODELS = """
    class Helper:
        def assist(self): ...
        def other(self): ...
    class Config:
        def load(self): ...
    class A:
        def ping(self): ...
    class B:
        def ping(self): ...
"""


def M(body: str) -> str:
    """The shared model classes followed by `body`, each dedented on its own (they are indented differently)."""
    return textwrap.dedent(MODELS).lstrip("\n") + textwrap.dedent(body).lstrip("\n")


def target(w, r):
    return w.sym(r)


def assert_inferred(w, r, expected, *caveats):
    assert (r.status, w.sym(r)) == ("INFERRED", expected), (r.status, r.reason)
    assert "inferred_receiver_type" in r.evidence["caveats"]
    for c in caveats:
        assert c in r.evidence["caveats"]


# ---------------------------------------------------------------------------- annotations

def test_parameter_annotations_plain_string_optional_and_pep604(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        from typing import Optional
        def f(a: Helper, b: "Helper", c: Optional[Helper], d: Helper | None, e: "Optional[Helper]"):
            a.assist()
            b.assist()
            c.assist()
            d.assist()
            e.assist()
    """)})
    for expr in ("a.assist", "b.assist", "c.assist", "d.assist", "e.assist"):
        assert_inferred(w, w.call("m.py", expr), ("m.py", "Helper.assist"))
    r = w.call("m.py", "a.assist")
    assert any(s["k"] == "receiver_type" and s["via"] == "annotation" and s["cls"] == "Helper" for s_ in [r] for s in s_.evidence["steps"])


def test_union_annotations_are_ambiguous_when_every_class_has_the_member(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        from typing import Union
        def f(a: Union[A, B], b: A | B):
            a.ping()
            b.ping()
    """)})
    for expr in ("a.ping", "b.ping"):
        r = w.call("m.py", expr)
        assert (r.status, r.reason, r.candidate_count, r.target_symbol_id) == ("AMBIGUOUS", "union_type", 2, None)
        assert sorted(w.qn(c.symbol_id) for c in r.candidates) == [("m.py", "A.ping"), ("m.py", "B.ping")]


def test_annotations_that_are_not_a_plain_internal_class_give_no_type(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        import os
        from typing import Optional, Union
        def Optional2(x): ...
        def f(a: list[Helper], b: "Unknown", c: os.PathLike, d: Union[Helper, int], e: Helper(), g: Optional2[Helper], h: f):
            a.assist()
            b.assist()
            c.assist()
            d.assist()
            e.assist()
            g.assist()
            h.assist()
    """)})
    for expr in ("a.assist", "b.assist", "c.assist", "d.assist", "e.assist", "g.assist", "h.assist"):
        r = w.call("m.py", expr)
        assert (r.status, r.reason) == ("UNRESOLVED", "untyped_receiver"), expr


def test_a_user_defined_optional_is_not_typings_optional(tmp_path):
    w = world(tmp_path, {"m.py": M("class Optional:\n    def __class_getitem__(cls, x): ...\ndef f(a: Optional[Helper]):\n    a.assist()\n")})
    assert w.call("m.py", "a.assist").reason == "untyped_receiver"


def test_annotation_through_imports_and_module_attributes(tmp_path):
    w = world(tmp_path, {"models.py": textwrap.dedent(MODELS).lstrip("\n"), "m.py": """
        import models
        from models import Helper as H
        def f(a: H, b: models.Config, c: "models.Helper"):
            a.assist()
            b.load()
            c.other()
    """})
    assert_inferred(w, w.call("m.py", "a.assist"), ("models.py", "Helper.assist"))
    assert_inferred(w, w.call("m.py", "b.load"), ("models.py", "Config.load"))
    assert_inferred(w, w.call("m.py", "c.other"), ("models.py", "Helper.other"))


def test_a_declared_variable_type_wins_over_its_value(tmp_path):
    w = world(tmp_path, {"m.py": M("def f():\n    x: Helper = make()\n    y: Config\n    x.assist()\n    y.load()\n")})
    assert_inferred(w, w.call("m.py", "x.assist"), ("m.py", "Helper.assist"))
    assert_inferred(w, w.call("m.py", "y.load"), ("m.py", "Config.load"))


# ---------------------------------------------------------------------------- local assignments

def test_a_local_constructed_object_has_the_constructed_type(tmp_path):
    w = world(tmp_path, {"models.py": textwrap.dedent(MODELS).lstrip("\n"), "m.py": """
        import models
        from models import Helper
        def f():
            a = Helper()
            b = models.Helper(1, x=2)
            a.assist()
            b.other()
    """})
    r = w.call("m.py", "a.assist")
    assert_inferred(w, r, ("models.py", "Helper.assist"))
    assert any(s["k"] == "receiver_type" and s["via"] == "constructor_call" for s in r.evidence["steps"])
    assert_inferred(w, w.call("m.py", "b.other"), ("models.py", "Helper.other"))


def test_every_binding_of_a_name_must_be_typed(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        def agree():
            x = Helper()
            x = Helper()
            x.assist()
        def union(flag):
            if flag:
                x = A()
            else:
                x = B()
            x.ping()
        def only_one_provides():
            x = Helper()
            x = Config()
            x.load()
        def none_is_ignored(flag):
            x = None
            if flag:
                x = Helper()
            x.assist()
        def one_unknown():
            x = Helper()
            x = something()
            x.assist()
        def only_none():
            x = None
            x.assist()
        def untyped_param(x):
            x = Helper()
            x.assist()
    """)})
    assert_inferred(w, w.call("m.py", "x.assist", nth=0), ("m.py", "Helper.assist"))
    u = w.call("m.py", "x.ping")
    assert (u.status, u.reason, u.candidate_count) == ("AMBIGUOUS", "union_type", 2)
    one = w.call("m.py", "x.load")
    assert_inferred(w, one, ("m.py", "Config.load"), "union_member_in_one_class")
    assert_inferred(w, w.call("m.py", "x.assist", nth=1), ("m.py", "Helper.assist"))
    assert w.call("m.py", "x.assist", nth=2).reason == "untyped_receiver"
    assert w.call("m.py", "x.assist", nth=3).reason == "untyped_receiver"
    assert w.call("m.py", "x.assist", nth=4).reason == "untyped_receiver"          # an untyped parameter that is rebound


def test_targets_that_do_not_prove_a_class_are_never_typed(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        def f(items, make):
            for e in items:
                e.assist()
            with Helper() as w:
                w.assist()
            try:
                pass
            except Exception as err:
                err.assist()
            a, b = pair()
            a.assist()
            n = Helper()
            n += 1
            n.assist()
            if (m := Helper()):
                m.assist()
    """)})
    for expr in ("e.assist", "w.assist", "err.assist", "a.assist", "n.assist"):
        assert w.call("m.py", expr).reason in ("untyped_receiver",), expr
    assert w.call("m.py", "m.assist").reason == "untyped_receiver"                  # walrus: not modelled


def test_types_come_from_declarations_not_from_method_names(tmp_path):
    w = world(tmp_path, {"m.py": M("def f(x, y):\n    z = unknown()\n    x.assist()\n    y.ping()\n    z.load()\n")})
    for expr in ("x.assist", "y.ping", "z.load"):
        assert w.call("m.py", expr).reason == "untyped_receiver"                    # each exists on exactly one class


def test_lambda_parameters_and_comprehension_variables_shadow_a_typed_name(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        def f(x: Helper, items):
            a = lambda x: x.assist()
            b = [x.assist() for x in items]
            x.assist()
    """)})
    assert w.call("m.py", "x.assist", nth=0).reason == "untyped_receiver"
    assert w.call("m.py", "x.assist", nth=1).reason == "untyped_receiver"
    assert w.call("m.py", "x.assist", nth=2).status == "INFERRED"


# ---------------------------------------------------------------------------- return annotations and call chains

def test_return_annotations_type_the_result_of_a_call(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        from typing import Optional
        def make() -> Helper: ...
        def make_opt() -> "Optional[Helper]": ...
        def make_list() -> list[Helper]: ...
        def make_plain(): ...
        class F:
            def build(self) -> Helper: ...
            @staticmethod
            def sbuild() -> "Helper": ...
            def use(self):
                self.build().assist()
                F.sbuild().other()
        def use():
            make().assist()
            make_opt().other()
            make_list().append(1)
            make_plain().assist()
            Helper().assist()
            x = make()
            x.other()
    """)})
    for expr, tgt in (("make().assist", "Helper.assist"), ("make_opt().other", "Helper.other"), ("self.build().assist", "Helper.assist"),
                      ("F.sbuild().other", "Helper.other"), ("Helper().assist", "Helper.assist"), ("x.other", "Helper.other")):
        assert_inferred(w, w.call("m.py", expr), ("m.py", tgt))
    assert w.call("m.py", "make_list().append").reason == "untyped_receiver"
    assert w.call("m.py", "make_plain().assist").reason == "untyped_receiver"
    assert any(s["k"] == "receiver_type" and s["via"] == "return_annotation" for s in w.call("m.py", "make().assist").evidence["steps"])


def test_the_call_itself_is_still_resolved_separately(tmp_path):
    w = world(tmp_path, {"m.py": M("def make() -> Helper: ...\ndef use():\n    make().assist()\n")})
    r = w.call("m.py", "make")
    assert (r.status, w.sym(r)) == ("EXACT", ("m.py", "make"))


# ---------------------------------------------------------------------------- instance attributes

ATTRS = M("""
    class Svc:
        shared = Helper()
        def __init__(self, cfg: Config, other):
            self.cfg = cfg
            self.helper = Helper()
            self.maybe = None
            self.mixed = Helper()
            self.untyped = other
        def reset(self):
            self.helper = Helper()
            self.maybe = Helper()
            self.mixed = unknown()
        def go(self):
            self.cfg.load()
            self.helper.assist()
            self.maybe.other()
            self.mixed.assist()
            self.untyped.assist()
            self.shared.assist()
            self.nope.assist()
    class Sub(Svc):
        def more(self):
            self.helper.other()
""")


def test_attributes_are_typed_when_every_assignment_is(tmp_path):
    w = world(tmp_path, {"m.py": ATTRS})
    assert_inferred(w, w.call("m.py", "self.cfg.load"), ("m.py", "Config.load"))                 # through an annotated parameter
    r = w.call("m.py", "self.helper.assist")
    assert_inferred(w, r, ("m.py", "Helper.assist"))
    assert any(s["k"] == "receiver_type" and s["via"] == "attribute_assignment" for s in r.evidence["steps"])
    assert_inferred(w, w.call("m.py", "self.maybe.other"), ("m.py", "Helper.other"))             # None is ignored
    assert_inferred(w, w.call("m.py", "self.shared.assist"), ("m.py", "Helper.assist"))          # a class variable
    assert_inferred(w, w.call("m.py", "self.helper.other"), ("m.py", "Helper.other"))            # inherited attribute (in Sub)
    for expr in ("self.mixed.assist", "self.untyped.assist"):
        assert w.call("m.py", expr).reason == "untyped_receiver", expr                           # one untypable assignment
    assert w.call("m.py", "self.nope.assist").reason == "member_not_found"                       # no such attribute at all


def test_property_return_annotation_types_the_attribute(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        class P:
            @property
            def helper(self) -> Helper: ...
            @property
            def raw(self): ...
            def go(self):
                self.helper.assist()
                self.raw.assist()
    """)})
    r = w.call("m.py", "self.helper.assist")
    assert_inferred(w, r, ("m.py", "Helper.assist"))
    assert any(s["k"] == "receiver_type" and s["via"] == "property_return" for s in r.evidence["steps"])
    assert w.call("m.py", "self.raw.assist").reason == "untyped_receiver"


def test_attribute_cycles_terminate_and_stay_unresolved(tmp_path):
    w = world(tmp_path, {"m.py": "class A:\n    def __init__(self):\n        self.a = self.b\n        self.b = self.a\n"
                                 "    def go(self):\n        self.a.run()\n"})
    assert w.call("m.py", "self.a.run").status == "UNRESOLVED"


def test_union_attribute_and_blocked_unions(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        class Both:
            def __init__(self, flag):
                if flag:
                    self.v = A()
                else:
                    self.v = B()
            def go(self):
                self.v.ping()
        class WithExternal(Exception):
            def ping(self): ...
        class Unknown(Missing): ...
        def f(x: A | WithExternal, y: A | Unknown, z: A | Config):
            x.ping()
            y.ping()
            z.ping()
            z.nope()
    """)})
    both = w.call("m.py", "self.v.ping")
    assert (both.status, both.reason, both.candidate_count) == ("AMBIGUOUS", "union_type", 2)
    assert w.call("m.py", "x.ping").status == "AMBIGUOUS"                      # both define ping
    y = w.call("m.py", "y.ping")
    assert (y.status, y.reason) == ("UNRESOLVED", "mro_incomplete")           # Unknown could provide it: cannot rule it out
    assert_inferred(w, w.call("m.py", "z.ping"), ("m.py", "A.ping"), "union_member_in_one_class")
    assert w.call("m.py", "z.nope").reason == "member_not_found"


# ---------------------------------------------------------------------------- dispatch, evidence, stability

def test_a_typed_receiver_lists_the_subclasses_that_may_override(tmp_path):
    w = world(tmp_path, {"m.py": """
        class Base:
            def run(self): ...
        class Sub(Base):
            def run(self): ...
        def f(b: Base):
            b.run()
    """})
    r = w.call("m.py", "b.run")
    assert_inferred(w, r, ("m.py", "Base.run"), "runtime_class_may_be_subclass")
    assert r.evidence["details"]["overridden_in"] == ["Sub"]


def test_typed_receivers_with_incomplete_hierarchies_are_not_proven(tmp_path):
    w = world(tmp_path, {"m.py": "class E(Exception):\n    def own(self): ...\nclass U(Missing): ...\n"
                                 "def f(e: E, u: U):\n    e.own()\n    e.args()\n    u.x()\n"})
    assert_inferred(w, w.call("m.py", "e.own"), ("m.py", "E.own"))
    assert w.call("m.py", "e.args").reason == "external_base"
    assert w.call("m.py", "u.x").reason == "mro_incomplete"


def test_inference_is_stable_under_unrelated_additions(tmp_path):
    base = {"m.py": M("def f(x: Helper):\n    x.assist()\n    y = Config()\n    y.load()\n")}
    before = world(tmp_path / "1", base)
    after = world(tmp_path / "2", {**base, "z.py": "class Helper:\n    def assist(self): ...\nclass Config:\n    def load(self): ...\n"})
    for expr in ("x.assist", "y.load"):
        a, b = before.call("m.py", expr), after.call("m.py", expr)
        assert (a.status, a.reason, a.evidence) == (b.status, b.reason, b.evidence)


def test_removing_the_annotation_removes_the_link(tmp_path):
    typed = world(tmp_path / "1", {"m.py": M("def f(x: Helper):\n    x.assist()\n")})
    untyped = world(tmp_path / "2", {"m.py": M("def f(x):\n    x.assist()\n")})
    assert typed.call("m.py", "x.assist").status == "INFERRED" and untyped.call("m.py", "x.assist").status == "UNRESOLVED"


def test_evidence_of_typed_calls_is_small_deterministic_and_id_free(tmp_path):
    files = {"m.py": ATTRS}
    a, b = world(tmp_path / "1", files), world(tmp_path / "2", files)
    for expr in ("self.helper.assist", "self.cfg.load", "self.maybe.other"):
        x, y = a.call("m.py", expr), b.call("m.py", expr)
        assert x.evidence == y.evidence
        text = json.dumps(x.evidence, sort_keys=True)
        assert len(text) <= 2048 and not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", text)


def test_every_typed_result_satisfies_the_contract(tmp_path):
    w = world(tmp_path, {"m.py": ATTRS})
    for r in w.call_results.values():
        assert (r.status in ("EXACT", "INFERRED")) == (r.target_symbol_id is not None) and r.target_file_id is None
        if r.status == "AMBIGUOUS":
            assert r.target_symbol_id is None and all(c.symbol_id for c in r.candidates)


def test_annotations_are_evaluated_in_the_enclosing_scope_not_the_functions_own(tmp_path):
    w = world(tmp_path, {"m.py": M("""
        def f(Helper, x: Helper):
            x.assist()
        class Outer:
            class Helper:
                def inner_only(self): ...
            def g(self, y: Helper):
                y.inner_only()
    """)})
    assert_inferred(w, w.call("m.py", "x.assist"), ("m.py", "Helper.assist"))            # the parameter `Helper` is not the type
    assert_inferred(w, w.call("m.py", "y.inner_only"), ("m.py", "Outer.Helper.inner_only"))   # the class body's `Helper`
