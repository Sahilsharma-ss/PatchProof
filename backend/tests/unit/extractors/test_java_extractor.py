"""Java extractor: golden facts from a realistic fixture plus the problems found in the audit."""
import unittest

from tests.unit.extractors.helpers import by_name, call_names, parse_fixture, parse_source, walk


class TestAccount(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = parse_fixture("java", "Account.java")
        cls.s = by_name(cls.info)

    def test_parses_cleanly_and_knows_its_module(self):
        self.assertIsNone(self.info.parse_error)
        self.assertEqual(self.info.module_name, "com.acme.Account")
        self.assertEqual(self.info.exports, ["Account"])
        self.assertTrue(self.info.has_main_guard)

    def test_symbol_kinds(self):
        kinds = {n: self.s[n].symbol_type for n in
                 ("Account", "Account.Visitor", "Account.Status", "Account.Point",
                  "Account.Marker", "Account.Shape")}
        self.assertEqual(kinds, {"Account": "CLASS", "Account.Visitor": "INTERFACE",
                                 "Account.Status": "ENUM", "Account.Point": "CLASS",
                                 "Account.Marker": "INTERFACE", "Account.Shape": "INTERFACE"})
        self.assertIn("record", self.s["Account.Point"].tags)
        self.assertIn("annotation_type", self.s["Account.Marker"].tags)
        self.assertIn("sealed", self.s["Account.Shape"].tags)
        self.assertIn("local", self.s["Account.run.Local"].tags)

    def test_constructors_and_chaining(self):
        ctors = [s for s in walk(self.info.symbols) if "constructor" in s.tags and s.parent_name == "Account"]
        self.assertEqual(len(ctors), 2)
        chained = next(c for c in ctors[0].calls if c.called_name == "this")
        self.assertTrue(chained.is_self_call)
        self.assertTrue(any(c.is_super_call for c in ctors[1].calls))
        self.assertIn("compact_constructor", self.s["Account.Point.Point"].tags)

    def test_method_facts(self):
        pick = self.s["Account.pick"]
        self.assertEqual(pick.return_type, "R")
        self.assertEqual(pick.parameters[-1].kind, "VAR_POSITIONAL")
        self.assertIn("varargs", pick.tags)
        self.assertEqual(pick.handled_exceptions, ["IOException", "RuntimeException"])
        self.assertIn("override", self.s["Account.compareTo"].tags)
        self.assertIn("entrypoint", self.s["Account.main"].tags)
        self.assertEqual(self.s["Account.run"].complexity, 4)

    def test_visibility(self):
        self.assertEqual(self.s["Account.log"].visibility, "private")
        self.assertEqual(self.s["Account.handle"].visibility, "package")
        self.assertEqual(self.s["Account.Visitor.visit"].visibility, "public")

    def test_enum_constants_are_constructor_calls(self):
        status = self.s["Account.Status"]
        self.assertEqual([v.name for v in status.variables], ["ACTIVE", "CLOSED"])
        self.assertEqual(sum(1 for c in status.calls if c.is_constructor), 2)

    def test_calls_in_run(self):
        calls = self.s["Account.run"].calls
        names = [c.called_name for c in calls]
        for expected in ("println", "stream", "map", "filter", "forEach", "trim", "append", "toString"):
            self.assertIn(expected, names)
        self.assertTrue(any(c.called_name == "StringBuilder" and c.is_constructor for c in calls))

    def test_javadoc_and_annotations(self):
        acc = self.s["Account"]
        self.assertEqual(acc.docstring, "An account.")
        self.assertEqual(acc.decorators, ["Entity", 'Table(name = "accounts")'])


class TestAuditFindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = parse_fixture("java", "Account.java")
        cls.s = by_name(cls.info)

    def test_package_name_is_set(self):                                      # audit: JV-7
        self.assertEqual(self.info.package_name, "com.acme")
        self.assertIsNone(parse_source("java", "class A {}", "A.java").package_name)

    def test_static_imports_are_flagged(self):                              # audit: JV-1
        static = {i.module: i for i in self.info.imports if i.is_static}
        self.assertEqual(set(static), {"java.lang.Math", "java.util.Collections"})
        self.assertEqual(static["java.lang.Math"].imported_names, ["max"])
        self.assertTrue(static["java.util.Collections"].is_star)
        regular = [i for i in self.info.imports if not i.is_static]
        self.assertEqual(sorted(i.module for i in regular), ["com.acme.util", "java.util", "java.util"])

    def test_method_references_are_flagged(self):                           # audit: JV-5
        refs = [c for c in self.s["Account.run"].calls if c.is_method_ref]
        self.assertEqual(sorted((c.receiver, c.called_name) for c in refs),
                         [("String", "trim"), ("this", "handle")])
        self.assertTrue(next(c for c in refs if c.called_name == "handle").is_self_call)

    def test_ordinary_calls_are_not_marked_as_references(self):
        calls = self.s["Account.run"].calls
        self.assertFalse(next(c for c in calls if c.called_name == "println").is_method_ref)

    def test_constructor_and_array_references(self):
        info = parse_source("java", "class O { void m(){ Supplier<X> s = X::new; IntFunction<int[]> f = int[]::new; } }", "O.java")
        refs = [c for c in by_name(info)["O.m"].calls]
        self.assertTrue(all(c.is_method_ref and c.is_constructor for c in refs))
        self.assertEqual([c.called_name for c in refs], ["X", "int[]"])

    def test_implements_is_not_inheritance(self):                           # audit: JV-2
        acc = self.s["Account"]
        self.assertEqual(acc.base_classes, ["BaseEntity"])
        self.assertEqual(acc.interfaces, ["Serializable", "Comparable"])
        self.assertEqual(acc.class_keywords["implements"], "Serializable, Comparable<Account<T, ID>>")

    def test_interface_extends_stays_a_base(self):
        info = parse_source("java", "interface I extends A, B<String> {}", "I.java")
        i = by_name(info)["I"]
        self.assertEqual((i.base_classes, i.interfaces), (["A", "B"], []))

    def test_type_parameters_are_populated(self):                           # audit: JV-3
        self.assertEqual(self.s["Account"].type_parameters, ["T extends Comparable<T>", "ID"])
        self.assertEqual(self.s["Account.pick"].type_parameters, ["R extends Number"])
        self.assertEqual(self.s["Account.Visitor"].type_parameters, ["V"])
        self.assertEqual(self.s["Account.handle"].type_parameters, [])

    def test_nested_types_keep_their_own_attributes(self):                  # audit: JV-5b
        self.assertEqual([a.name for a in self.s["Account"].instance_attributes], ["tags", "owner", "counts"])
        self.assertEqual([a.name for a in self.s["Account.Status"].instance_attributes], ["code"])
        self.assertEqual([a.name for a in self.s["Account.Point"].instance_attributes], ["x", "y"])

    def test_raises_names_types_not_variables(self):                        # audit: JV-4
        raises = self.s["Account.pick"].raises
        self.assertNotIn("e", raises)
        self.assertEqual(set(raises), {"IOException", "IllegalStateException", "RuntimeException"})

    def test_throw_of_unknown_expression_is_not_reported_as_a_type(self):
        info = parse_source("java", "class A { void m(){ throw build(); } void n(Exception ex){ throw ex; } }", "A.java")
        self.assertEqual(by_name(info)["A.m"].raises, [])
        self.assertEqual(by_name(info)["A.n"].raises, [])

    def test_throw_new_and_throws_clause(self):
        info = parse_source("java", "class A { void m() throws IOException { throw new IllegalStateException(\"x\"); } }", "A.java")
        self.assertEqual(by_name(info)["A.m"].raises, ["IOException", "IllegalStateException"])


class TestRobustness(unittest.TestCase):
    def test_unusual_files_do_not_crash(self):
        for name, src in {
            "module-info": "module com.acme { requires java.sql; exports com.acme.api; }",
            "package-info": "/** doc */ package com.acme;",
            "empty": "", "comments": "// nothing\n/* x */",
            "enum bodies": "enum Op { ADD { int apply(int a,int b){ return a+b; } }; abstract int apply(int a,int b); }",
            "iface": "interface I { static int f(){ return 1; } private void g(){} int C = 1; }",
            "unicode": "package p;\r\nclass Ünï { String s = \"€\"; void m(){ call(s); } }\r\n",
        }.items():
            info = parse_source("java", src, "T.java")
            self.assertIsNone(info.parse_error, name)

    def test_syntax_error_still_yields_the_valid_methods(self):
        info = parse_source("java", "class A { void m( { } void ok(){ fine(); } }", "A.java")
        self.assertIsNotNone(info.parse_error)
        self.assertEqual(call_names(by_name(info)["A.ok"]), ["fine"])

    def test_unicode_class_and_line_numbers(self):
        info = parse_source("java", "package p;\r\nclass Ünï {\r\n  void m(){ call(); }\r\n}\r\n", "T.java")
        self.assertEqual(by_name(info)["Ünï.m"].start_line, 3)


if __name__ == "__main__":
    unittest.main()
