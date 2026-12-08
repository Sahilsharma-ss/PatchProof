"""JavaScript reference resolution (doc 10), J0: the raw facts the JavaScript resolver depends on, as STORED rows."""
import unittest
import uuid

from app.services.row_mapper import map_contents, map_file_row
from tests.unit.extractors.helpers import parse_source


def rows(src: str, name: str = "m.js", lang: str = "js"):
    info = parse_source(lang, src, name)
    return info, map_file_row(info, uuid.uuid4(), uuid.uuid4(), None), map_contents(info, uuid.uuid4(), uuid.uuid4())


def imps(src: str, **kw):
    _, _, c = rows(src, **kw)
    return [(i["module_name"], i["imported_name"], i["alias"], i["extra"].get("kind")) for i in c.imports]


class TestImportKinds(unittest.TestCase):
    def test_esm_import_has_no_kind_marker_and_binds_names(self):
        self.assertEqual(imps('import d, { a as b } from "./x";'),
                         [("./x", "default", "d", None), ("./x", "a", "b", None)])

    def test_namespace_import_keeps_its_alias(self):                                       # J0: was lost by the row mapper
        self.assertEqual(imps('import * as ns from "./x";'), [("./x", "*", "ns", None)])
        self.assertEqual(imps('import d, * as ns from "./x";'), [("./x", "default", "d", None), ("./x", "*", "ns", None)])

    def test_reexports_are_marked_and_alias_is_the_exported_name(self):
        self.assertEqual(imps('export { a as b, c } from "./x";'), [("./x", "a", "b", "reexport"), ("./x", "c", None, "reexport")])
        self.assertEqual(imps('export * from "./x";'), [("./x", "*", None, "reexport")])
        self.assertEqual(imps('export * as ns from "./x";'), [("./x", "*", "ns", "reexport")])
        self.assertEqual(imps('export { default } from "./x";'), [("./x", "default", None, "reexport")])

    def test_require_forms_are_marked(self):
        self.assertEqual(imps('const m = require("./x");'), [("./x", None, "m", "require")])
        self.assertEqual(imps('const { a, b: c } = require("./x");'), [("./x", "a", None, "require"), ("./x", "b", "c", "require")])
        self.assertEqual(imps('const t = require("./x").thing;'), [("./x", "thing", "t", "require")])
        self.assertEqual(imps('function f() { return require("./x")(1); }'), [("./x", None, None, "require")])

    def test_dynamic_import_is_marked(self):
        self.assertEqual(imps('async function f() { return import("./x"); }'), [("./x", None, None, "dynamic")])

    def test_typescript_import_equals_require_is_marked(self):
        self.assertEqual(imps('import m = require("./x");', name="m.ts", lang="ts"), [("./x", None, "m", "require")])


class TestModuleSystem(unittest.TestCase):
    def system(self, src):
        _, f, _ = rows(src)
        return f["extra"].get("module_system"), f["extra"].get("exports_opaque")

    def test_esm_cjs_mixed_and_none(self):
        self.assertEqual(self.system("export function f() {}"), ("esm", None))
        self.assertEqual(self.system("exports.f = function () {};"), ("cjs", None))
        self.assertEqual(self.system("module.exports = { a: 1 };"), ("cjs", None))
        self.assertEqual(self.system("export const a = 1;\nexports.b = 2;"), ("mixed", None))
        self.assertEqual(self.system("console.log(1);"), (None, None))

    def test_opaque_exports_are_flagged(self):
        self.assertEqual(self.system("module.exports = { ...other };"), ("cjs", True))
        self.assertEqual(self.system("module.exports = make();"), ("cjs", True))


class TestPythonUnaffected(unittest.TestCase):
    def test_python_star_import_has_no_alias_and_no_kind(self):
        _, _, c = rows("from m import *\n", name="m.py", lang="py")
        self.assertEqual([(i["imported_name"], i["alias"], i["extra"].get("kind")) for i in c.imports], [("*", None, None)])


if __name__ == "__main__":
    unittest.main()


class TestTypeScriptFacts(unittest.TestCase):
    """TypeScript resolution (doc 12): facts the TypeScript resolver reads."""

    def test_export_declare_is_an_export(self):
        _, f, c = rows("export declare function declared(x: number): void;\nexport declare class K { m(): void }\nexport declare const k: number;\n",
                       name="d.d.ts", lang="ts")
        self.assertEqual(f["extra"]["exports"], ["declared", "K", "k"])
        self.assertEqual(f["extra"]["export_targets"], {"declared": "declared", "K": "K", "k": "k"})

    def test_fields_declared_in_the_class_body_are_stored_with_their_types(self):
        _, _, c = rows("class A {\n  private r: Repo;\n  x = new Y();\n  static s: Map<string, number> = new Map();\n"
                       "  constructor(private p: P) { this.q = 1; }\n}\n", name="a.ts", lang="ts")
        got = {(v["variable_name"], v["scope"], v.get("variable_type")) for v in c.variables}
        self.assertIn(("r", "INSTANCE", "Repo"), got)
        self.assertIn(("x", "INSTANCE", None), got)
        self.assertIn(("s", "CLASS", "Map<string, number>"), got)
        self.assertIn(("p", "INSTANCE", "P"), got)
        self.assertEqual(len([v for v in c.variables if v["variable_name"] == "q"]), 1)          # no duplicate copies

    def test_javascript_class_fields_are_stored_too(self):
        _, _, c = rows("class A {\n  x = new Y();\n  static s = 1;\n}\n")
        self.assertEqual({(v["variable_name"], v["scope"]) for v in c.variables}, {("x", "INSTANCE"), ("s", "CLASS")})
