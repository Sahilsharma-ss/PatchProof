"""
Valid syntax that the pinned tree-sitter grammars reject, and the same-length retry that recovers it (M1).

Found on real repositories: zod's core files use TypeScript 4.7 variance annotations (`<out T>`), which
tree-sitter-typescript 0.23.2 cannot parse, and a CityMatch component had a bare `&` in JSX text, which
tree-sitter-javascript 0.25.0 rejects. Both made the whole file PARTIAL, so none of its calls could be EXACT.
"""
import time
import unittest

from app.services.parser.versions import PARSER_VERSIONS
from tests.unit.extractors.helpers import by_name, parse_source


class TestVarianceAnnotations(unittest.TestCase):
    SRC = """\
export interface Box<out T> { get(): T }
export interface Sink<in T> { put(v: T): void }
export interface Both<in out T> { swap(v: T): T }
export interface Multi<
  /** @ts-ignore Cast variance */
  out A extends object = {},
  // a line comment between the separator and the modifier
  out B = A,
> { a: A; b: B }
export class Cell<out T> { constructor(public value: T) {} map(): T { return this.value } }
export type Fn<in A, out R> = (a: A) => R;
export function use(b: Box<string>): string { return b.get() }
"""

    def test_a_file_with_variance_annotations_parses_cleanly(self):
        info = parse_source("ts", self.SRC, "v.ts")
        self.assertIsNone(info.parse_error)
        names = set(by_name(info))
        self.assertTrue({"Box", "Sink", "Both", "Multi", "Cell", "Cell.map", "Fn", "use"} <= names, names)

    def test_positions_are_those_of_the_original_source(self):
        """The masked copy has the same length, so every line number is unchanged (and text is read from the original)."""
        info = parse_source("ts", self.SRC, "v.ts")
        s = by_name(info)
        self.assertEqual((s["Box"].start_line, s["Box"].end_line), (1, 1))
        self.assertEqual(s["Multi"].start_line, 4)
        self.assertEqual(s["Cell"].start_line, 10)
        self.assertEqual(s["use"].start_line, 12)

    def test_results_equal_those_of_the_same_file_without_annotations(self):
        plain = self.SRC.replace("out ", "").replace("in out ", "").replace("in ", "")
        a = parse_source("ts", self.SRC, "v.ts")
        b = parse_source("ts", plain, "v.ts")
        shape = lambda i: sorted((s.qualified_name, s.symbol_type, s.start_line) for s in by_name(i).values())  # noqa: E731
        self.assertEqual([x for x in shape(a) if x[0] != "Multi"], [x for x in shape(b) if x[0] != "Multi"])

    def test_ordinary_code_with_in_and_out_words_is_untouched(self):
        src = "export function f(o: Record<string, number>) { for (const k in o) { const out = o[k]; if (k in o) return out } return 0 }\n"
        info = parse_source("ts", src, "w.ts")
        self.assertIsNone(info.parse_error)
        self.assertIn("f", by_name(info))

    def test_a_genuine_syntax_error_is_still_reported(self):
        info = parse_source("ts", "export interface Box<out T> { get(: T }\n", "bad.ts")
        self.assertIsNotNone(info.parse_error)

    def test_the_masking_scans_stay_linear_on_hostile_input(self):
        """Only the masking is timed (tree-sitter's own error recovery on such input is not ours to bound)."""
        from app.services.parser.extractors.typescript_extractor import TypeScriptExtractor
        ex = TypeScriptExtractor()
        hostile = [b"a" + b" in x" * 200_000,
                   (b"x<" + b" " * 50 + b"/**/" * 30 + b"out T,\n") * 3000,
                   (b"<\n" + b"// c\n" * 60 + b"out T\n") * 2000,
                   b">" + b"x&" * 300_000 + b"<"]
        start = time.time()
        for h in hostile:
            ex._blank_variance(h)
            ex._blank_jsx_ampersands(h)
        self.assertLess(time.time() - start, 10)


class TestJsxAmpersands(unittest.TestCase):
    SRC = """\
import React from "react";
export default function Form() {
  return (
    <div>
      <Label>Distance & Travel</Label>
      <Label>Tom &amp; Jerry</Label>
      <Label>a && b</Label>
      <Label>{x && y}</Label>
    </div>
  );
}
"""

    def test_bare_ampersands_in_jsx_text_parse_in_jsx_and_tsx(self):
        for lang, name in (("js", "Form.jsx"), ("ts", "Form.tsx")):
            info = parse_source(lang, self.SRC, name)
            self.assertIsNone(info.parse_error, name)
            self.assertIn("Form", by_name(info), name)

    def test_logical_and_in_code_is_not_blanked(self):
        info = parse_source("js", "export const ok = (a, b) => a && b;\nexport const t = (<p>x &amp; y</p>);\n", "c.jsx")
        self.assertIsNone(info.parse_error)

    def test_an_intersection_type_in_a_tsx_file_is_not_damaged(self):
        src = ("type A = Array<string> & Record<string, number>;\n"
               "export interface Box<out T> { v: T }\n"
               "export const el = <p>R &amp; D</p>;\n")
        info = parse_source("ts", src, "i.tsx")
        self.assertIsNone(info.parse_error)
        self.assertTrue({"A", "Box"} <= set(by_name(info)))

    def test_a_broken_jsx_file_still_reports_its_error(self):
        info = parse_source("js", "const x = (<div>a & b</div>;\n", "bad.jsx")
        self.assertIsNotNone(info.parse_error)


class TestVersionBump(unittest.TestCase):
    def test_stored_javascript_and_typescript_rows_are_re_extracted(self):
        self.assertGreaterEqual(PARSER_VERSIONS["javascript"], 5)
        self.assertGreaterEqual(PARSER_VERSIONS["typescript"], 5)


if __name__ == "__main__":
    unittest.main()
