"""Python classes: bases, C3 MRO, member lookup, self/cls/super, constructors, hierarchy edges (R4). Pure."""
from __future__ import annotations

import json
import re

import pytest

from tests.unit.resolution.helpers import world

DIAMOND = """
    class A:
        def f(self): ...
        def only_a(self): ...
    class B(A):
        def f(self): ...
    class C(A):
        def f(self): ...
    class D(B, C):
        def g(self):
            self.f()
            self.only_a()
            super().f()
"""


# ---------------------------------------------------------------------------- bases and MRO

def test_c3_linearization_of_chains_and_diamonds(tmp_path):
    w = world(tmp_path, {"m.py": DIAMOND + "    class Leaf(D): ...\n"})
    assert w.mro("m.py", "D") == (["D", "B", "C", "A"], "COMPLETE")
    assert w.mro("m.py", "Leaf")[0] == ["Leaf", "D", "B", "C", "A"]
    assert w.mro("m.py", "A") == (["A"], "COMPLETE")


def test_inconsistent_hierarchies_and_cycles_are_not_trusted_and_terminate(tmp_path):
    w = world(tmp_path, {"m.py": """
        class A: ...
        class B: ...
        class X(A, B): ...
        class Y(B, A): ...
        class Z(X, Y):
            def go(self):
                self.zzz()
        class P(Q): ...
        class Q(P): ...
        class R(P):
            def go(self):
                self.zzz()
    """})
    assert w.mro("m.py", "Z") == (["Z"], "INVALID")
    assert w.mro("m.py", "P")[1] in ("UNKNOWN", "INVALID") and w.mro("m.py", "Q")[1] in ("UNKNOWN", "INVALID")
    assert w.mro("m.py", "R")[1] == "UNKNOWN"
    assert w.call("m.py", "self.zzz", nth=0).reason == "mro_incomplete" and w.call("m.py", "self.zzz", nth=1).reason == "mro_incomplete"


def test_bases_resolve_where_the_class_statement_stands(tmp_path):
    w = world(tmp_path, {"base.py": "class Root: ...\nclass Mixin: ...\n", "pkg/__init__.py": "from .core import Engine\n",
                         "pkg/core.py": "class Engine: ...\n",
                         "m.py": """
                             import base as b
                             from base import Root as R
                             from pkg import Engine
                             class A(R): ...
                             class B(b.Mixin, Engine): ...
                             class Outer:
                                 class Inner(R): ...
                                 class Sibling(Inner): ...
                         """})
    assert w.qn(w.base("m.py", "A").target_symbol_id) == ("base.py", "Root")
    assert [w.qn(w.base("m.py", "B", i).target_symbol_id) for i in (0, 1)] == [("base.py", "Mixin"), ("pkg/core.py", "Engine")]
    assert w.qn(w.base("m.py", "Outer.Sibling").target_symbol_id) == ("m.py", "Outer.Inner")     # visible in Outer's body
    assert w.mro("m.py", "B")[0] == ["B", "Mixin", "Engine"]


def test_external_object_generic_unresolved_ambiguous_and_dynamic_bases(tmp_path):
    w = world(tmp_path, {"m.py": """
        import sys
        from typing import Generic, TypeVar
        T = TypeVar("T")
        class A(Exception): ...
        class B(object): ...
        class C(Generic[T]): ...
        class D(Missing): ...
        class E(make()): ...
        if sys.platform == "x":
            class Opt: ...
        else:
            class Opt: ...
        class F(Opt): ...
        class G(A, D): ...
    """})
    assert (w.base("m.py", "A").status, w.base("m.py", "A").evidence["external"]["qualname"]) == ("EXTERNAL", "Exception")
    assert w.base("m.py", "B").evidence["external"]["qualname"] == "object"
    c = w.base("m.py", "C")
    assert (c.status, c.evidence["external"]["qualname"], "generic_alias" in c.evidence["caveats"]) == ("EXTERNAL", "typing.Generic", True)
    assert w.base("m.py", "D").reason == "name_not_found"
    assert w.base("m.py", "E").reason == "unsupported_construct"
    f = w.base("m.py", "F")
    assert (f.status, f.reason, f.candidate_count) == ("AMBIGUOUS", "conditional_definitions", 2) and f.target_symbol_id is None
    assert w.mro("m.py", "A") == (["A", "Exception"], "EXTERNAL") and w.mro("m.py", "B") == (["B"], "COMPLETE")
    assert w.mro("m.py", "F")[1] == "UNKNOWN" and w.mro("m.py", "G")[1] == "UNKNOWN"


def test_a_base_that_is_not_a_class_or_is_itself_is_not_linked(tmp_path):
    w = world(tmp_path, {"m.py": "def f(): ...\nimport os\nclass A(f): ...\nclass B(os): ...\nclass C(C): ...\n"})
    for name in "ABC":
        r = w.base("m.py", name)
        assert r.status == "UNRESOLVED", name


def test_a_base_resolved_through_a_failed_import_is_unresolved(tmp_path):
    w = world(tmp_path, {"m.py": "from nowhere_here import Base\nclass A(Base): ...\n", "n.py": "from m import missing\nclass B(missing): ...\n"})
    assert w.base("m.py", "A").status == "EXTERNAL"            # not in the repository: an external base
    assert w.base("n.py", "B").reason == "import_unresolved"


# ---------------------------------------------------------------------------- member lookup through the MRO

def test_self_calls_follow_the_mro_and_are_inferred_with_the_overriding_subclasses_listed(tmp_path):
    w = world(tmp_path, {"m.py": DIAMOND})
    f = w.call("m.py", "self.f")
    assert (f.status, w.sym(f), f.method) == ("INFERRED", ("m.py", "B.f"), "inherited_method")
    assert "runtime_class_may_be_subclass" in f.evidence["caveats"]
    only = w.call("m.py", "self.only_a")
    assert (only.status, w.sym(only), only.method) == ("INFERRED", ("m.py", "A.only_a"), "inherited_method")
    mro_step = next(s for s in f.evidence["steps"] if s["k"] == "mro")
    assert mro_step["chain"] == ["D", "B", "C", "A"] and mro_step["state"] == "COMPLETE"


def test_overriding_subclasses_are_not_stored_in_call_evidence_but_are_derivable_from_the_edges(tmp_path):
    """A stored list would depend on files that import this one and go stale without this file changing."""
    w = world(tmp_path, {"m.py": """
        class Base:
            def run(self):
                return self.step()
            def step(self): ...
        class A(Base):
            def step(self): ...
        class B(A):
            def step(self): ...
        class C(Base): ...
    """})
    r = w.call("m.py", "self.step")
    assert (r.status, w.sym(r), r.method) == ("INFERRED", ("m.py", "Base.step"), "self_method")
    assert "runtime_class_may_be_subclass" in r.evidence["caveats"] and "details" not in r.evidence
    assert w.overrides() == {("A.step", "Base.step"), ("B.step", "A.step")}


def test_cls_calls_and_cls_constructor(tmp_path):
    w = world(tmp_path, {"m.py": """
        class Base:
            @classmethod
            def build(cls):
                cls.helper()
                return cls()
            @classmethod
            def helper(cls): ...
        class Sub(Base): ...
    """})
    h = w.call("m.py", "cls.helper")
    assert (h.status, w.sym(h), h.method) == ("INFERRED", ("m.py", "Base.helper"), "cls_method")
    c = w.call("m.py", "cls")
    assert (c.status, w.sym(c), c.method) == ("INFERRED", ("m.py", "Base"), "constructor") and "runtime_class_may_be_subclass" in c.evidence["caveats"]


def test_named_class_attribute_calls_are_proven_by_lookup(tmp_path):
    w = world(tmp_path, {"m.py": """
        class Base:
            @staticmethod
            def make(): ...
            @classmethod
            def build(cls): ...
            def inst(self): ...
        class Leaf(Base): ...
        def use(e):
            Base.make()
            Leaf.build()
            Leaf.make()
            Base.inst(e)
            Base.nope()
    """})
    for expr, target, method in (("Base.make", "Base.make", "static_class_call"), ("Leaf.build", "Base.build", "inherited_method"),
                                 ("Leaf.make", "Base.make", "inherited_method"), ("Base.inst", "Base.inst", "static_class_call")):
        r = w.call("m.py", expr)
        assert (r.status, w.sym(r), r.method) == ("EXACT", ("m.py", target), method), expr
    assert w.call("m.py", "Base.nope").reason == "member_not_found"


def test_metaclass_or_unknown_decorator_caps_a_class_call_at_inferred(tmp_path):
    w = world(tmp_path, {"m.py": """
        class Meta(type): ...
        class A(metaclass=Meta):
            @staticmethod
            def make(): ...
        class B:
            @registry.wrap
            @staticmethod
            def make(): ...
        def use():
            A.make()
            B.make()
            A()
    """})
    assert w.call("m.py", "A.make").status == "INFERRED" and "metaclass" in w.call("m.py", "A.make").evidence["caveats"]
    b = w.call("m.py", "B.make")
    assert b.status == "INFERRED" and "decorated:wrap" in b.evidence["caveats"]
    a = w.call("m.py", "A")
    assert (a.status, a.method) == ("INFERRED", "constructor") and "metaclass" in a.evidence["caveats"]


def test_super_follows_the_mro_after_the_enclosing_class(tmp_path):
    w = world(tmp_path, {"m.py": """
        class A:
            def f(self): ...
            def g(self): ...
        class B(A):
            def f(self): ...
        class C(A):
            def f(self): ...
        class D(B, C):
            def f(self):
                super().f()
                super().g()
                def inner():
                    return super().g()
                super().nope()
    """})
    first = w.call("m.py", "super().f")
    assert (first.status, w.sym(first), first.method) == ("INFERRED", ("m.py", "B.f"), "super_method")
    assert w.sym(w.call("m.py", "super().g", nth=0)) == ("m.py", "A.g")
    assert w.call("m.py", "super().nope").reason == "member_not_found"
    assert w.call("m.py", "super").status == "EXTERNAL"                  # the builtin `super` call itself


def test_super_outside_a_method_and_with_a_foreign_class_is_not_resolved(tmp_path):
    w = world(tmp_path, {"m.py": """
        class A:
            def f(self): ...
        class B(A):
            def f(self):
                super(A, self).f()
                super(B, self).f()
        def free():
            super().f()
    """})
    assert w.call("m.py", "super(A, self).f").reason == "unsupported_construct"
    assert w.sym(w.call("m.py", "super(B, self).f")) == ("m.py", "A.f")
    assert w.call("m.py", "super().f").reason == "unsupported_construct"


def test_object_members_external_bases_and_unknown_bases(tmp_path):
    w = world(tmp_path, {"m.py": """
        class Plain:
            def __init__(self):
                super().__init__()
                self.__str__()
                self.missing()
        class Err(Exception):
            def helper(self): ...
            def go(self):
                self.helper()
                self.with_traceback(None)
                super().__init__()
        class Odd(Unknown):
            def own(self): ...
            def go(self):
                self.own()
                self.other()
    """})
    s = w.call("m.py", "super().__init__", nth=0)
    assert (s.status, s.evidence["external"]["qualname"], s.method) == ("EXTERNAL", "object.__init__", "builtin")
    assert w.call("m.py", "self.__str__").evidence["external"]["qualname"] == "object.__str__"
    assert w.call("m.py", "self.missing").reason == "member_not_found"
    assert w.sym(w.call("m.py", "self.helper")) == ("m.py", "Err.helper")            # found before the external base
    assert w.call("m.py", "self.with_traceback").reason == "external_base"
    assert w.call("m.py", "super().__init__", nth=1).reason == "external_base"
    assert w.sym(w.call("m.py", "self.own")) == ("m.py", "Odd.own") and w.call("m.py", "self.other").reason == "mro_incomplete"


def test_properties_data_attributes_and_shadowing(tmp_path):
    w = world(tmp_path, {"m.py": """
        class A:
            limit = 3
            def __init__(self):
                self.cb = None
                self.run = None
            @property
            def prop(self): ...
            def run(self): ...
            def go(self):
                self.prop()
                self.limit()
                self.cb()
                self.cb.fire()
                self.run()
    """})
    assert w.call("m.py", "self.prop").reason == "callable_value" and w.call("m.py", "self.limit").reason == "callable_value"
    assert w.call("m.py", "self.cb").reason == "callable_value"
    assert w.call("m.py", "self.cb.fire").reason == "untyped_receiver"          # a data attribute: its type is R5's, not `member_not_found`
    r = w.call("m.py", "self.run")
    assert (r.status, w.sym(r)) == ("INFERRED", ("m.py", "A.run")) and "shadowing_possible" in r.evidence["caveats"]


def test_overloads_and_conditional_methods(tmp_path):
    w = world(tmp_path, {"m.py": """
        import sys
        from typing import overload
        class A:
            @overload
            def f(self, x: int): ...
            @overload
            def f(self, x: str): ...
            def f(self, x): ...
            if sys.platform == "x":
                def g(self): ...
            else:
                def g(self): ...
            def use(self):
                self.f(1)
                self.g()
    """})
    assert w.sym(w.call("m.py", "self.f")) == ("m.py", "A.f") and w.call("m.py", "self.f").status == "INFERRED"
    g = w.call("m.py", "self.g")
    assert (g.status, g.reason, g.candidate_count) == ("AMBIGUOUS", "conditional_definitions", 2)


def test_self_in_closures_staticmethods_and_lambdas(tmp_path):
    w = world(tmp_path, {"m.py": """
        class A:
            def f(self): ...
            def run(self):
                def inner():
                    return self.f()
                cb = lambda self: self.f()
                return inner, cb
            @staticmethod
            def s(x):
                x.f()
            def noself():
                pass
    """})
    assert w.sym(w.call("m.py", "self.f", nth=0)) == ("m.py", "A.f")                 # closure over the method's self
    assert w.call("m.py", "self.f", nth=1).reason == "untyped_receiver"              # the lambda's own `self`
    assert w.call("m.py", "x.f").reason == "untyped_receiver"                        # a staticmethod has no self


def test_self_itself_is_not_callable_through_a_link(tmp_path):
    w = world(tmp_path, {"m.py": "class A:\n    def f(self):\n        self()\n"})
    assert w.call("m.py", "self").reason == "callable_value"


# ---------------------------------------------------------------------------- constructors

def test_constructor_links_the_class_and_records_the_init_found_through_the_mro(tmp_path):
    w = world(tmp_path, {"m.py": """
        class Base:
            def __init__(self, x): ...
        class WithInit(Base):
            def __init__(self): ...
        class Inherits(Base): ...
        class Nothing: ...
        class Ext(Exception): ...
        class Unk(Missing): ...
        def mk():
            WithInit()
            Inherits(1)
            Nothing()
            Ext()
            Unk()
    """})
    expect = {"WithInit": "WithInit.__init__", "Inherits": "Base.__init__", "Nothing": None, "Ext": None, "Unk": None}
    for name, init in expect.items():
        r = w.call("m.py", name)
        assert (r.status, w.sym(r)[1], r.method) == ("EXACT", name, "constructor"), name          # the class, not __init__
        assert r.evidence.get("details", {}).get("init") == init, name
    steps = {n: [s for s in w.call("m.py", n).evidence["steps"] if s["k"] == "init"][0]["via"] for n in expect}
    assert steps == {"WithInit": "mro", "Inherits": "mro", "Nothing": "none", "Ext": "external", "Unk": "unknown"}


def test_nested_and_module_qualified_classes(tmp_path):
    w = world(tmp_path, {"lib.py": "class Tool:\n    @classmethod\n    def make(cls): ...\n", "m.py": """
        import lib
        class Outer:
            class Inner: ...
        def use():
            Outer.Inner()
            lib.Tool()
            lib.Tool.make()
    """})
    assert w.sym(w.call("m.py", "Outer.Inner")) == ("m.py", "Outer.Inner") and w.call("m.py", "Outer.Inner").method == "constructor"
    assert w.call("m.py", "lib.Tool").method == "constructor"
    t = w.call("m.py", "lib.Tool.make")
    assert (t.status, w.sym(t), t.method) == ("EXACT", ("lib.py", "Tool.make"), "static_class_call")


# ---------------------------------------------------------------------------- hierarchy results

def test_base_resolutions_link_classes_only_and_carry_evidence(tmp_path):
    w = world(tmp_path, {"m.py": "class A: ...\nclass B(A, Exception): ...\n"})
    a = w.base("m.py", "B", 0)
    assert (a.status, w.qn(a.target_symbol_id), a.method) == ("EXACT", ("m.py", "A"), "class_base") and a.target_file_id is None
    assert a.evidence["steps"][0] == {"k": "class", "file": "m.py", "line": 2, "name": "B"}
    assert w.base("m.py", "B", 1).status == "EXTERNAL"
    assert {(b.class_symbol_id, b.index) for b in w.hierarchy.bases} == {(w.klass("m.py", "B").symbol_id, 0), (w.klass("m.py", "B").symbol_id, 1)}


def test_override_edges_stay_inside_the_proven_mro(tmp_path):
    w = world(tmp_path, {"m.py": """
        class A:
            def f(self): ...
            def g(self): ...
            def __p(self): ...
            @property
            def prop(self): ...
            def h(self): ...
        class B(A):
            def f(self): ...
            def __p(self): ...
            @property
            def prop(self): ...
            def h(self): ...
            def h(self): ...
        class C(B):
            def f(self): ...
            def new(self): ...
        class Mixed(Exception, A):
            def f(self): ...
        class Odd(Missing, A):
            def f(self): ...
        def f(): ...
    """})
    assert w.overrides() == {("B.f", "A.f"), ("C.f", "B.f")}
    # prop (property), __p (private), h (two definitions) are skipped; Mixed/Odd have an external/unknown base before A


def test_override_in_a_diamond_picks_the_first_proven_ancestor(tmp_path):
    w = world(tmp_path, {"m.py": DIAMOND})
    assert w.overrides() == {("B.f", "A.f"), ("C.f", "A.f")}                         # D defines no f; B and C each override A.f


def test_override_edges_are_exact_with_evidence_and_inferred_for_partial_files(tmp_path):
    w = world(tmp_path, {"m.py": "class A:\n    def f(self): ...\nclass B(A):\n    def f(self): ...\n",
                         "p.py": "from m import A\nclass C(A):\n    def f(self): ...\n\nx = = 1\n"})
    exact = next(o for o in w.hierarchy.overrides if w.qn(o.method_id) == ("m.py", "B.f"))
    assert (exact.status, exact.method) == ("EXACT", "override")
    assert exact.evidence["target_key"] == {"path": "m.py", "qualified_name": "A.f"} and exact.evidence["steps"][0]["k"] == "class"
    partial = next(o for o in w.hierarchy.overrides if w.qn(o.method_id) == ("p.py", "C.f"))
    assert partial.status == "INFERRED" and "partial_file" in partial.evidence["caveats"]


# ---------------------------------------------------------------------------- stability

def test_results_are_deterministic_and_do_not_depend_on_unrelated_classes(tmp_path):
    base = {"m.py": DIAMOND}
    a = world(tmp_path / "1", base)
    b = world(tmp_path / "2", {**base, "other.py": "class A:\n    def f(self): ...\nclass Z(A):\n    def f(self): ...\n"})
    for expr in ("self.f", "self.only_a", "super().f"):
        x, y = a.call("m.py", expr), b.call("m.py", expr)
        assert (x.status, x.reason, x.method, x.evidence) == (y.status, y.reason, y.method, y.evidence), expr
    text = json.dumps(a.call("m.py", "self.f").evidence, sort_keys=True)
    assert len(text) <= 2048 and not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", text)


def test_every_class_call_result_satisfies_the_contract(tmp_path):
    w = world(tmp_path, {"m.py": DIAMOND})
    for r in w.call_results.values():
        assert (r.status in ("EXACT", "INFERRED")) == (r.target_symbol_id is not None) and r.target_file_id is None
        assert r.evidence["method"] == r.method
