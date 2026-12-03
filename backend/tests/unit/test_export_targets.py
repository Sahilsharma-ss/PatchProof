"""Exported name -> local name, so `export { a as b }` and `export default A`
can be followed from an importer to the definition."""
import textwrap
import unittest
import uuid

from app.services.parser.extractors.javascript_extractor import JavaScriptExtractor
from app.services.parser.extractors.typescript_extractor import TypeScriptExtractor
from app.services.row_mapper import map_contents, map_file_row


def js(source: str, path: str = "m.js"):
    return JavaScriptExtractor().extract_source(textwrap.dedent(source), path)


class TestExportTargets(unittest.TestCase):

    def test_alias_default_and_direct_exports(self):
        info = js("""
            export class Shape {}
            export class Circle extends Shape {}
            export default Shape;
            function internalHelper() {}
            export { internalHelper as helper };
        """)
        self.assertEqual(info.export_targets, {
            "Shape": "Shape", "Circle": "Circle",
            "default": "Shape", "helper": "internalHelper",
        })

    def test_commonjs_forms(self):
        info = js("""
            function a() {}
            function b() {}
            module.exports = { a, renamed: b };
            exports.c = a;
        """)
        self.assertEqual(info.export_targets["a"], "a")
        self.assertEqual(info.export_targets["renamed"], "b")
        self.assertEqual(info.export_targets["c"], "a")

    def test_reexport_has_no_local_target(self):
        info = js('export { x as y } from "./other.js";')
        self.assertIn("y", info.exports)
        self.assertNotIn("y", info.export_targets)   # `x` is not local to this file

    def test_typescript_export_equals(self):
        info = TypeScriptExtractor().extract_source("class Foo {}\nexport = Foo;\n", "m.ts")
        self.assertEqual(info.export_targets.get("="), "Foo")

    def test_no_exports_gives_empty_map(self):
        self.assertEqual(js("function f() {}").export_targets, {})

    def test_mapper_stores_file_map_and_symbol_names(self):
        info = js("""
            export class Shape {}
            export default Shape;
            function internalHelper() {}
            export { internalHelper as helper };
        """)
        repo_id, file_id = uuid.uuid4(), uuid.uuid4()

        frow = map_file_row(info, repo_id, file_id, None)
        self.assertEqual(frow["extra"]["export_targets"],
                         {"Shape": "Shape", "default": "Shape", "helper": "internalHelper"})

        syms = {r["qualified_name"]: r for r in map_contents(info, repo_id, file_id).symbols}
        self.assertEqual(sorted(syms["Shape"]["extra"]["exported_as"]), ["Shape", "default"])
        self.assertEqual(syms["internalHelper"]["extra"]["exported_as"], ["helper"])

    def test_methods_never_get_exported_as(self):
        info = js("export class Shape { area() {} }")
        syms = {r["qualified_name"]: r for r in map_contents(info, uuid.uuid4(), uuid.uuid4()).symbols}
        self.assertNotIn("exported_as", (syms["Shape.area"]["extra"] or {}))


if __name__ == "__main__":
    unittest.main()
