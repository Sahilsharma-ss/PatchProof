"""JavaScript extractor: golden facts from realistic fixtures plus the problems found in the audit."""
import unittest

from tests.unit.extractors.helpers import all_calls, by_name, call_names, parse_fixture, parse_source


class TestEsModules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = parse_fixture("js", "esm.mjs")
        cls.s = by_name(cls.info)

    def test_parses_cleanly(self):
        self.assertIsNone(self.info.parse_error)
        self.assertEqual(self.info.directives, ["use strict"])

    def test_imports_with_aliases_default_namespace_and_side_effect(self):
        imports = {i.module: i for i in self.info.imports}
        logger = imports["./logger.js"]
        self.assertEqual(logger.imported_names, ["default", "warn", "error"])
        self.assertEqual(logger.name_aliases, {"default": "defaultLogger", "error": "logError"})
        ns = imports["../utils/index.js"]
        self.assertTrue(ns.is_star)
        self.assertEqual(ns.alias, "utils")
        self.assertEqual(imports["./side-effect.js"].imported_names, [])
        self.assertEqual(imports["pkg-name"].name_aliases, {"a": "aa"})

    def test_dynamic_import_is_an_import_not_a_call(self):
        self.assertIn("./lazy.js", [i.module for i in self.info.imports])
        self.assertNotIn("import", [c.called_name for c in all_calls(self.info)])

    def test_export_forms(self):
        self.assertEqual(
            set(self.info.exports),
            {"TAX", "counter", "add", "fetchUser", "Account", "default", "plus", "RATE", "*", "ns", "Other"},
        )
        t = self.info.export_targets
        self.assertEqual((t["plus"], t["RATE"], t["default"]), ("add", "TAX", "Account"))

    def test_default_exported_class_is_tagged_default(self):                 # audit: JS-3
        acc = self.s["Account"]
        self.assertIn("exported", acc.tags)
        self.assertIn("default_export", acc.tags)
        self.assertEqual(acc.base_classes, ["Base"])
        self.assertEqual(acc.interfaces, [])

    def test_parameters(self):
        add = self.s["add"]
        self.assertEqual([(p.name, p.default_value, p.kind) for p in add.parameters],
                         [("a", None, "POSITIONAL_OR_KEYWORD"), ("b", "2", "POSITIONAL_OR_KEYWORD"),
                          ("rest", None, "VAR_POSITIONAL")])
        fetch = self.s["fetchUser"]
        self.assertEqual([f.name for f in fetch.parameters[0].fields], ["id", "active"])

    def test_class_members(self):
        self.assertIn("static", self.s["Account.create"].tags)
        self.assertIn("constructor", self.s["Account.constructor"].tags)
        self.assertIn("property", self.s["Account.total"].tags)
        self.assertIn("async", self.s["Account.stream"].tags)
        self.assertIn("generator", self.s["Account.stream"].tags)
        self.assertEqual(self.s["Account.#audit"].visibility, "private")

    def test_getter_and_setter_get_distinct_ids(self):
        ids = [s.symbol_id for s in self.s.values()]
        self.assertEqual(len(ids), len(set(ids)))

    def test_calls_and_flags(self):
        self.assertTrue(any(c.is_constructor for c in self.s["Account.create"].calls))
        sup = next(c for c in self.s["Account.constructor"].calls if c.called_name == "super")
        self.assertTrue(sup.is_super_call)
        audit = next(c for c in self.s["Account.deposit"].calls if c.called_name == "#audit")
        self.assertTrue(audit.is_self_call)
        self.assertEqual(self.s["Account.deposit"].raises, ["Error"])
        self.assertEqual(self.s["Account.deposit"].complexity, 2)

    def test_nested_functions_own_their_calls(self):
        self.assertEqual(call_names(self.s["outer"]), ["inner"])
        self.assertEqual(call_names(self.s["outer.inner"]), ["helper"])

    def test_object_literal_methods(self):
        for name in ("handlers.onOk", "handlers.onFail", "handlers.onTick"):
            self.assertIn("object_method", self.s[name].tags)


class TestCommonJs(unittest.TestCase):
    def test_require_forms_become_imports(self):
        info = parse_fixture("js", "cjs.cjs")
        imports = {i.module: i for i in info.imports}
        self.assertEqual(imports["fs"].alias, "fs")
        self.assertEqual(imports["path"].name_aliases, {"resolve": "res"})
        self.assertEqual(imports["lodash"].imported_names, ["chunk"])

    def test_module_exports_object(self):
        info = parse_fixture("js", "cjs.cjs")
        self.assertEqual(set(info.exports), {"read", "write", "Store", "VERSION", "helper"})
        s = by_name(info)
        self.assertIn("exported", s["read"].tags)
        self.assertEqual(call_names(s["Store.add"]), ["push"])


class TestJsx(unittest.TestCase):
    def test_react_component_and_jsx_usage(self):
        info = parse_fixture("js", "view.jsx")
        s = by_name(info)
        self.assertIn("react_component", s["Counter"].tags)
        self.assertIn("uses_hooks", s["Counter"].tags)
        jsx = [c for c in s["Counter"].calls if c.call_kind == "JSX"]
        self.assertEqual([c.called_name for c in jsx], ["Button"])
        self.assertIn("class_component", s["Legacy"].tags)
        self.assertEqual(info.export_targets["default"], "Counter")


class TestAuditFindings(unittest.TestCase):
    def test_function_stored_on_an_object_is_a_symbol(self):                 # audit: JS-1
        info = parse_fixture("js", "legacy.js")
        s = by_name(info)
        self.assertIn("Person.create", s)
        self.assertIn("static_assignment", s["Person.create"].tags)
        self.assertIn("Person", call_names(s["Person.create"]))
        self.assertNotIn("Person", [c.called_name for c in info.module_calls])   # no longer misattributed

    def test_static_assignment_on_arbitrary_objects_and_arrows(self):
        info = parse_source("js", "lib.helper = function () { run(); };\nlib.fast = () => go();", "a.js")
        s = by_name(info)
        self.assertEqual(call_names(s["lib.helper"]), ["run"])
        self.assertEqual(call_names(s["lib.fast"]), ["go"])
        self.assertEqual(info.module_calls, [])

    def test_this_assignment_is_not_treated_as_static(self):
        info = parse_source("js", "this.x = function () { y(); };", "a.js")
        self.assertEqual([s.qualified_name for s in by_name(info).values()], [])

    def test_prototype_methods_still_work(self):
        info = parse_fixture("js", "legacy.js")
        self.assertIn("prototype_method", by_name(info)["Person.greet"].tags)

    def test_named_function_expression_keeps_its_name(self):                  # audit: JS-2
        info = parse_fixture("js", "anon_fn.js")
        s = by_name(info)
        self.assertIn("handler", s)
        self.assertEqual(info.export_targets["default"], "handler")
        self.assertIn("default_export", s["handler"].tags)

    def test_anonymous_module_exports_function_is_still_named_default(self):
        info = parse_source("js", "module.exports = function (a) { b(a); };", "a.js")
        self.assertIn("default", by_name(info))

    def test_matches_export_default_function_naming(self):
        info = parse_source("js", "export default function handler(a) { return a; }", "a.js")
        self.assertIn("handler", by_name(info))

    def test_jsdoc_is_captured_for_constructor_functions(self):
        info = parse_fixture("js", "legacy.js")
        self.assertIn("Legacy constructor style", by_name(info)["Person"].docstring)

    def test_class_field_arrow_functions_are_methods(self):
        s = by_name(parse_fixture("js", "legacy.js"))
        self.assertIn("field_function", s["Clicker.handle"].tags)
        self.assertEqual(call_names(s["Clicker.handle"]), ["onClick"])

    def test_anonymous_and_vue_style_defaults(self):
        self.assertIn("default", by_name(parse_fixture("js", "anon_default.mjs")))
        vue = by_name(parse_fixture("js", "vue.mjs"))
        self.assertIn("default.methods.go", vue)


class TestRecovery(unittest.TestCase):
    def test_bare_ampersand_in_jsx_text_now_parses_cleanly(self):             # InfoForm.jsx case (fixed in M1)
        # tree-sitter-javascript 0.25.0 rejects a bare `&` in JSX text; the extractor re-parses a same-length masked copy.
        info = parse_fixture("js", "broken.jsx")
        self.assertIsNone(info.parse_error)
        names = [s.name for s in info.symbols]
        self.assertEqual(names, ["Ok", "Label", "AfterBroken"])
        self.assertEqual(call_names(by_name(info)["AfterBroken"]), ["helper"])

    def test_a_genuine_syntax_error_still_yields_the_surrounding_symbols(self):
        src = "export function Ok() { return 1; }\nexport function Bad() { return ( ; }\nexport function After() { return helper(); }\n"
        info = parse_source("js", src, "genuine.js")
        self.assertIsNotNone(info.parse_error)
        self.assertIn("Ok", [s.name for s in info.symbols])
        self.assertIn("After", [s.name for s in info.symbols])

    def test_bom_and_crlf_keep_correct_line_numbers(self):
        info = parse_fixture("js", "bom_crlf.mjs")
        self.assertIsNone(info.parse_error)
        fn = by_name(info)["café"]
        self.assertEqual((fn.start_line, fn.end_line), (3, 5))
        self.assertIn("Doc with emoji", fn.docstring)

    def test_call_column_is_a_utf8_byte_offset(self):
        src = 'const s = "ééé€€"; foo(1);\n'
        info = parse_source("js", src, "a.js")
        col = info.module_calls[0].column
        self.assertEqual(col, len(src[: src.index("foo")].encode("utf-8")))
        self.assertNotEqual(col, src.index("foo"))                            # documented, not a char offset

    def test_large_generated_file_is_handled(self):
        src = ";".join("export function f%d(a){return g%d(a)}" % (i, i) for i in range(1500))
        info = parse_source("js", src, "big.mjs")
        self.assertIsNone(info.parse_error)
        self.assertEqual(len(info.symbols), 1500)


if __name__ == "__main__":
    unittest.main()
