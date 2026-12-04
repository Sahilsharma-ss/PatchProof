"""Java reference resolution (doc 15): the raw facts the Java resolver depends on, as STORED rows."""
import unittest
import uuid

from app.services.parser.versions import PARSER_VERSIONS
from app.services.row_mapper import map_contents
from tests.unit.extractors.helpers import parse_source

SRC = '''package p;
class A {
  void t(java.util.List<String> xs, Object o) {
    xs.forEach(x -> x.length());
    xs.forEach((String s) -> s.trim());
    if (o instanceof String str) { str.length(); }
    Runnable r = new Runnable() { public void run() { go(); } };
    f(1, "a");
  }
}
'''


def contents(src=SRC):
    return map_contents(parse_source("java", src, "A.java"), uuid.uuid4(), uuid.uuid4())


def call(c, expr):
    return next(k for k in c.function_calls if k["extra"]["callee_expr"] == expr)


class TestJavaFacts(unittest.TestCase):
    def test_lambda_parameters_shadow_names_inside_the_lambda_only(self):
        c = contents()
        self.assertEqual(call(c, "x.length")["extra"]["lambda_params"], ["x"])
        self.assertEqual(call(c, "s.trim")["extra"]["lambda_params"], ["s"])           # typed parameter too
        self.assertNotIn("lambda_params", call(c, "xs.forEach")["extra"])               # the enclosing call is outside the lambda
        self.assertNotIn("lambda_params", call(c, "f")["extra"])

    def test_anonymous_class_bodies_are_marked_so_names_in_them_are_not_trusted(self):
        self.assertEqual(call(contents(), "go")["extra"]["lambda_params"], ["<anonymous>"])

    def test_pattern_and_lambda_variables_are_recorded_with_their_kind(self):
        kinds = sorted(v["extra"]["kind"] for v in contents().variables)
        self.assertIn("PATTERN", kinds)
        self.assertEqual(kinds.count("LAMBDA_PARAM"), 1)                                # the typed one is not an untyped lambda name

    def test_call_arguments_are_kept_as_source_text(self):
        k = call(contents(), "f")
        self.assertEqual((k["arguments"], k["extra"]["arg_count"]), (["1", '"a"'], 2))

    def test_the_parser_version_was_bumped_so_stored_rows_are_re_extracted(self):
        self.assertGreaterEqual(int(str(PARSER_VERSIONS["java"]).split(".")[0]), 2)

    def test_package_and_interfaces_are_stored(self):
        info = parse_source("java", "package a.b;\ninterface I {}\nclass C extends B implements I, J {}\n", "C.java")
        self.assertEqual(info.package_name, "a.b")
        c = next(s for s in info.symbols if s.name == "C")
        self.assertEqual((c.base_classes, c.interfaces), (["B"], ["I", "J"]))


class TestPrivateFields(unittest.TestCase):
    def test_private_fields_are_flagged_only_when_private(self):
        c = contents("class A { private int a; int b; static private int c; }\nrecord R(int x) {}\n")
        flags = {v["variable_name"]: v["extra"].get("is_private") for v in c.variables}
        self.assertEqual(flags, {"a": True, "b": None, "c": True, "x": True})          # record components are private fields
