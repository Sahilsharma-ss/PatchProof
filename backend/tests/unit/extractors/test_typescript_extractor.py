"""TypeScript extractor: golden facts from realistic fixtures plus the problems found in the audit."""
import unittest

from tests.unit.extractors.helpers import all_calls, by_name, call_names, parse_fixture, parse_source


class TestService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = parse_fixture("ts", "svc.ts")
        cls.s = by_name(cls.info)

    def test_parses_cleanly(self):
        self.assertIsNone(self.info.parse_error)

    def test_import_forms(self):
        imports = {i.module: i for i in self.info.imports}
        self.assertTrue(imports["./config"].is_type_checking)                 # `import type`
        self.assertEqual(imports["fs"].alias, "fs")                           # `import fs = require()`
        self.assertEqual(imports["lib"].alias, "ns")
        self.assertTrue(imports["lib"].is_star)

    def test_export_forms_including_export_equals(self):
        self.assertIn("=", self.info.exports)
        self.assertEqual(self.info.export_targets["="], "Util")
        self.assertEqual(self.info.export_targets["default"], "main")

    def test_symbol_kinds(self):
        kinds = {n: self.s[n].symbol_type for n in
                 ("User", "Id", "Mapper", "Role", "Flag", "Util", "UserService", "Shape", "ext")}
        self.assertEqual(kinds, {"User": "INTERFACE", "Id": "TYPE_ALIAS", "Mapper": "TYPE_ALIAS",
                                 "Role": "ENUM", "Flag": "ENUM", "Util": "NAMESPACE",
                                 "UserService": "CLASS", "Shape": "CLASS", "ext": "NAMESPACE"})
        self.assertIn("const_enum", self.s["Flag"].tags)
        self.assertIn("declare", self.s["legacy"].tags)

    def test_enum_members_and_namespace_members(self):
        self.assertEqual([v.name for v in self.s["Role"].variables], ["Admin", "User"])
        self.assertIn("Util.clamp", self.s)

    def test_interface_members(self):
        user = self.s["User"]
        self.assertEqual(user.base_classes, ["Base", "Other"])
        self.assertEqual(user.interfaces, [])
        names = [v.name for v in user.variables]
        self.assertEqual(names, ["id", "name", "tags", "onChange"])
        self.assertTrue(next(v for v in user.variables if v.name == "name").is_optional)

    def test_parameter_properties_become_instance_attributes(self):
        attrs = {a.name for a in self.s["UserService"].instance_attributes}
        self.assertTrue({"repo", "cfg"} <= attrs)
        ctor = self.s["UserService.constructor"]
        self.assertEqual([p.name for p in ctor.parameters], ["repo", "cfg", "opts"])
        self.assertTrue(ctor.parameters[2].is_optional)

    def test_member_modifiers_and_visibility(self):
        self.assertEqual(self.s["UserService.log"].visibility, "private")
        self.assertIn("abstract", self.s["Shape.area"].tags)
        self.assertIn("property", self.s["UserService.size"].tags)

    def test_overloads(self):
        overloads = [s for s in self.s.values() if s.name == "find2"]
        self.assertGreaterEqual(len(overloads), 1)
        self.assertIn("overload", self.s["UserService.find2"].tags)

    def test_decorator_is_recorded(self):
        self.assertEqual(self.s["UserService"].decorators, ['Injectable({ providedIn: "root" })'])


class TestAuditFindings(unittest.TestCase):
    def test_awaited_member_call_with_type_arguments_keeps_its_name(self):    # audit: TS-1
        info = parse_fixture("ts", "svc.ts")
        find = by_name(info)["UserService.find"]
        call = next(c for c in find.calls if c.called_name == "get")
        self.assertEqual((call.receiver, call.call_kind, call.is_await), ("this.repo", "ATTRIBUTE", True))
        self.assertNotIn(None, call_names(find))

    def test_awaited_call_variants(self):
        cases = {
            "async function f(){ await get<T>(a); }": (None, "get", "NAME"),
            "async function f(){ await a.b.c<T, U>(x); }": ("a.b", "c", "ATTRIBUTE"),
            "async function f(){ return await r.get<T>(i); }": ("r", "get", "ATTRIBUTE"),
            "async function f(){ await a.b(x); }": ("a", "b", "ATTRIBUTE"),
        }
        for src, expected in cases.items():
            c = by_name(parse_source("ts", src, "a.ts"))["f"].calls[0]
            self.assertEqual((c.receiver, c.called_name, c.call_kind), expected, src)
            self.assertTrue(c.is_await, src)

    def test_non_awaited_call_is_not_marked_awaited(self):
        c = by_name(parse_source("ts", "function f(){ x.get<T>(1); }", "a.ts"))["f"].calls[0]
        self.assertFalse(c.is_await)

    def test_implements_is_not_inheritance(self):                            # audit: TS-2
        s = by_name(parse_fixture("ts", "svc.ts"))
        svc = s["UserService"]
        self.assertEqual(svc.base_classes, ["BaseService"])
        self.assertEqual(svc.interfaces, ["Disposable", "Other"])
        only = by_name(parse_source("ts", "class A implements I, J<string> {}", "a.ts"))["A"]
        self.assertEqual((only.base_classes, only.interfaces), ([], ["I", "J"]))

    def test_type_parameters_are_a_list(self):                               # audit: TS-3
        s = by_name(parse_fixture("ts", "svc.ts"))
        self.assertEqual(s["identity"].type_parameters, ["T"])
        self.assertEqual(s["Mapper"].type_parameters, ["T", "R"])
        self.assertEqual(s["UserService"].type_parameters, ["T extends User"])
        self.assertEqual(s["User"].type_parameters, ["T extends object = {}"])

    def test_generic_method_type_parameters(self):
        s = by_name(parse_source("ts", "class S { find<R extends X>(id: number): R { return x; } }", "a.ts"))
        self.assertEqual(s["S.find"].type_parameters, ["R extends X"])
        self.assertIn("generic", s["S.find"].tags)

    def test_this_pseudo_parameter_is_not_a_parameter(self):                 # audit: TS-4
        s = by_name(parse_source(
            "ts", "class P { m(this: P, a: number) { return a; } }\nfunction f(this: Window, x) {}", "a.ts"))
        self.assertEqual([p.name for p in s["P.m"].parameters], ["a"])
        self.assertEqual([p.name for p in s["f"].parameters], ["x"])

    def test_non_this_parameters_are_unchanged(self):
        s = by_name(parse_source("ts", "function f(self, thisArg, x?: number) {}", "a.ts"))
        self.assertEqual([p.name for p in s["f"].parameters], ["self", "thisArg", "x"])


class TestTsx(unittest.TestCase):
    def test_typed_component_and_generic_jsx(self):
        info = parse_fixture("ts", "comp.tsx")
        s = by_name(info)
        self.assertIn("react_component", s["Modal"].tags)
        self.assertIn("react_component", s["Child"].tags)
        jsx = [c.called_name for c in s["Modal"].calls if c.call_kind == "JSX"]
        self.assertEqual(jsx, ["Child"])
        self.assertEqual(s["Child"].type_parameters, ["T"])
        self.assertEqual(info.export_targets["default"], "Modal")


class TestMisc(unittest.TestCase):
    def test_javascript_extractor_is_unaffected_by_await_unwrap(self):
        c = by_name(parse_source("js", "async function f(){ await a.b(x); }", "a.js"))["f"].calls[0]
        self.assertEqual((c.receiver, c.called_name, c.is_await), ("a", "b", True))

    def test_calls_helper(self):
        info = parse_source("ts", "a();\nfunction f(){ b(); }", "a.ts")
        self.assertEqual(sorted(c.called_name for c in all_calls(info)), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
