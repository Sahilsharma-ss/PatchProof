"""Step 3 / R1: raw facts the Python reference resolver depends on (design doc 08, section 12.1, E1-E4)."""
import unittest
import uuid

from app.services.row_mapper import map_contents
from tests.unit.extractors.helpers import all_calls, by_name, parse_source


def rows(src: str):
    info = parse_source("py", src, "m.py")
    return info, map_contents(info, uuid.uuid4(), uuid.uuid4())


class TestLambdaCalls(unittest.TestCase):                                   # E1
    def calls(self, src):
        info = parse_source("py", src, "m.py")
        return [(c.callee_expr, c.in_lambda) for c in all_calls(info)], info

    def test_call_in_lambda_body_belongs_to_the_enclosing_function(self):
        got, info = self.calls("def b():\n    f = lambda q: target(q)\n    return f(1)\n")
        self.assertEqual(sorted(got), [("f", False), ("target", True)])
        self.assertEqual([c.callee_expr for c in by_name(info)["b"].calls if c.in_lambda], ["target"])

    def test_module_level_and_class_body_lambdas(self):
        got, info = self.calls("cb = lambda: top()\nclass K:\n    h = lambda self: self.go()\n")
        self.assertEqual(sorted(got), [("self.go", True), ("top", True)])
        self.assertEqual([c.callee_expr for c in info.module_calls], ["top"])
        self.assertEqual([c.callee_expr for c in by_name(info)["K"].calls], ["self.go"])

    def test_nested_lambda_and_lambda_in_default_value(self):
        got, _ = self.calls("def f(cb=lambda: dflt()):\n    g = lambda: (lambda: inner())()\n")
        self.assertIn(("dflt", True), got)
        self.assertIn(("inner", True), got)

    def test_calls_outside_lambdas_are_not_flagged_and_are_not_duplicated(self):
        got, _ = self.calls("def f():\n    a()\n    g = lambda: b()\n    c(g)\n")
        self.assertEqual(sorted(got), [("a", False), ("b", True), ("c", False)])

    def test_self_call_is_detected_inside_a_lambda_in_a_method(self):
        info = parse_source("py", "class K:\n    def m(self):\n        return lambda: self.go()\n", "m.py")
        (call,) = [c for c in all_calls(info) if c.callee_expr == "self.go"]
        self.assertTrue(call.is_self_call and call.in_lambda)

    def test_lambda_parameters_do_not_leak_into_the_enclosing_scope(self):
        info = parse_source("py", "def f():\n    g = lambda q: q.bar()\n    return g\n", "m.py")
        self.assertNotIn("q", by_name(info)["f"].free_names)

    def test_lambda_parameters_are_recorded_on_the_calls_they_shadow(self):          # E6
        info = parse_source("py", "def f(helper):\n    g = lambda helper, *a, k=1, **kw: helper(a)\n"
                                  "    h = lambda x: (lambda y: x.go(y))\n    return helper()\n", "m.py")
        lam = [c for c in all_calls(info) if c.in_lambda and c.callee_expr == "helper"]
        assert lam and lam[0].lambda_params == ["a", "helper", "k", "kw"]
        inner = next(c for c in all_calls(info) if c.callee_expr == "x.go")
        assert inner.lambda_params == ["x", "y"]                                   # outer lambda's parameter included
        outside = [c for c in all_calls(info) if not c.in_lambda and c.callee_expr == "helper"]
        assert outside and outside[0].lambda_params == []

    def test_flag_is_persisted_on_the_call_row(self):
        _, c = rows("def f():\n    g = lambda: target()\n")
        (row,) = [r for r in c.function_calls if r["called_name"] == "target"]
        self.assertTrue(row["extra"]["in_lambda"])


class TestOuterWrites(unittest.TestCase):                                   # E2
    SRC = (
        "def handler():\n    return 1\n\n"
        "def other():\n    return 2\n\n"
        "def install():\n    global handler\n    handler = other\n\n"
        "def counter():\n    n = 0\n    def inc():\n        nonlocal n\n        n += 1\n    return inc\n"
    )

    def setUp(self):
        self.info = parse_source("py", self.SRC, "m.py")
        self.s = by_name(self.info)

    def test_global_write_is_recorded_as_a_global_write_not_a_local(self):
        (v,) = self.s["install"].variables
        self.assertEqual((v.name, v.kind, v.scope, v.value), ("handler", "GLOBAL_WRITE", "GLOBAL", "other"))
        self.assertEqual(self.s["install"].global_declarations, ["handler"])

    def test_nonlocal_augmented_write_is_recorded(self):
        (v,) = self.s["counter.inc"].variables
        self.assertEqual((v.name, v.kind), ("n", "NONLOCAL_WRITE"))
        self.assertEqual(self.s["counter.inc"].nonlocal_declarations, ["n"])
        self.assertEqual([x.name for x in self.s["counter"].variables], ["n"])      # the real local stays

    def test_declarations_and_writes_reach_the_stored_rows(self):
        _, c = rows(self.SRC)
        install = next(s for s in c.symbols if s["qualified_name"] == "install")
        self.assertEqual(install["extra"]["global_declarations"], ["handler"])
        writes = [v for v in c.variables if v["extra"].get("kind") == "GLOBAL_WRITE"]
        self.assertEqual([(w["variable_name"], w["scope"]) for w in writes], [("handler", "GLOBAL")])

    def test_unrelated_assignment_with_the_same_name_is_still_local(self):
        info = parse_source("py", "def f():\n    handler = 1\n", "m.py")
        (v,) = by_name(info)["f"].variables
        self.assertEqual((v.kind, v.scope), ("ASSIGN", "LOCAL"))


class TestClassKeywords(unittest.TestCase):                                 # E3
    def test_metaclass_is_stored_on_the_symbol_row(self):
        _, c = rows("class M(type):\n    pass\n\nclass K(object, metaclass=M):\n    pass\n")
        k = next(s for s in c.symbols if s["qualified_name"] == "K")
        self.assertEqual(k["extra"]["class_keywords"], {"metaclass": "M"})
        m = next(s for s in c.symbols if s["qualified_name"] == "M")
        self.assertNotIn("class_keywords", m["extra"])


class TestValueCallee(unittest.TestCase):                                   # E4
    def callee(self, expr):
        info = parse_source("py", f"def f(a):\n    x = {expr}\n", "m.py")
        (v,) = by_name(info)["f"].variables
        return v.value_callee

    def test_single_call_values(self):
        self.assertEqual(self.callee("Engine(a)"), "Engine")
        self.assertEqual(self.callee("pkg.mod.Engine(a, b=1)"), "pkg.mod.Engine")

    def test_other_values_have_no_callee(self):
        for expr in ("a", "1", "[Engine(a)]", "Engine(a).run()", "make()()", "a.b", "Engine(a) if a else None"):
            self.assertIsNone(self.callee(expr), expr)

    def test_value_callee_survives_a_long_argument_list(self):
        long_args = ", ".join(f"arg{i}" for i in range(200))
        info = parse_source("py", f"def f():\n    x = Engine({long_args})\n", "m.py")
        (v,) = by_name(info)["f"].variables
        self.assertLessEqual(len(v.value), 301)             # text is truncated ...
        self.assertEqual(v.value_callee, "Engine")          # ... the callee is not

    def test_persisted_on_instance_attributes_and_variables(self):
        _, c = rows("class K:\n    def __init__(self):\n        self.helper = Helper()\n")
        (v,) = [v for v in c.variables if v["variable_name"] == "helper"]
        self.assertEqual(v["extra"]["value_callee"], "Helper")


if __name__ == "__main__":
    unittest.main()


class TestShadowingFacts(unittest.TestCase):                                # E7, E8 (R3)
    def calls(self, src):
        info = parse_source("py", src, "m.py")
        return {c.callee_expr: c for c in all_calls(info)}

    def test_comprehension_variables_are_recorded_on_the_calls_inside_them(self):
        by = self.calls("def f(xs):\n    a = [g() for g in xs if g.ok()]\n    b = {k: v() for k, v in xs}\n    return h()\n")
        self.assertEqual(by["g"].comprehension_vars, ["g"])
        self.assertEqual(by["g.ok"].comprehension_vars, ["g"])
        self.assertEqual(by["v"].comprehension_vars, ["k", "v"])
        self.assertEqual(by["h"].comprehension_vars, [])                     # outside any comprehension

    def test_nested_comprehensions_and_module_level_and_lambda_bodies(self):
        by = self.calls("xs = [[f() for f in row] for row in rows]\nys = lambda: [g() for g in zs]\n")
        self.assertEqual(by["f"].comprehension_vars, ["f", "row"])
        self.assertEqual(by["g"].comprehension_vars, ["g"])
        self.assertTrue(by["g"].in_lambda)

    def test_comprehension_variables_do_not_become_module_variables(self):
        info = parse_source("py", "ys = [h() for h in hs]\n", "m.py")
        self.assertEqual([v.name for v in info.global_variables], ["ys"])

    def test_match_captures_are_variables(self):
        info = parse_source("py", "def f(c):\n    match c:\n        case [1, x]:\n            return x()\n", "m.py")
        (v,) = [v for v in by_name(info)["f"].variables if v.kind == "MATCH"]
        self.assertEqual((v.name, v.scope), ("x", "LOCAL"))

    def test_comprehension_vars_are_persisted(self):
        _, c = rows("def f(xs):\n    return [g() for g in xs]\n")
        (row,) = [r for r in c.function_calls if r["called_name"] == "g"]
        self.assertEqual(row["extra"]["comprehension_vars"], ["g"])
