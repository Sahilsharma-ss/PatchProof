"""Python extractor: golden facts from realistic fixtures plus the problems found in the audit."""
import unittest

from tests.unit.extractors.helpers import all_calls, by_name, call_names, parse_fixture, parse_source, walk


class TestModule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = parse_fixture("py", "mod.py")
        cls.s = by_name(cls.info)

    def test_clean_parse_and_module_facts(self):
        self.assertIsNone(self.info.parse_error)
        self.assertEqual(self.info.docstring, "Billing module docstring.")
        self.assertEqual(self.info.exports, ["Account", "apply_discount", "TAX"])
        self.assertTrue(self.info.has_main_guard)

    def test_import_forms(self):
        imports = self.info.imports
        by_mod = {(i.module, i.level): i for i in imports}
        self.assertEqual(by_mod[("sys", 0)].alias, "system")
        self.assertEqual(by_mod[("os.path", 0)].alias, "osp")
        self.assertEqual(by_mod[("collections", 0)].name_aliases, {"abc": "cabc"})
        self.assertTrue(by_mod[("up", 2)].is_star)
        self.assertEqual(by_mod[("pkg", 1)].name_aliases, {"thing": "other_thing"})
        guarded = [i for i in imports if i.module in ("ujson", "json")]
        self.assertTrue(all(i.is_conditional for i in guarded))
        self.assertTrue(next(i for i in imports if i.module == "models").is_type_checking)

    def test_parameter_kinds_defaults_and_annotations(self):
        p = {x.name: x for x in self.s["apply_discount"].parameters}
        self.assertEqual(p["price"].kind, "POSITIONAL_ONLY")
        self.assertEqual((p["pct"].default_value, p["pct"].type_hint), ("0.0", "float"))
        self.assertEqual(p["round_to"].kind, "KEYWORD_ONLY")
        self.assertEqual(p["opts"].kind, "VAR_KEYWORD")
        f = {x.name: x for x in self.s["fetch"].parameters}
        self.assertEqual(f["args"].kind, "VAR_POSITIONAL")
        self.assertEqual(f["timeout"].type_hint, "Optional[float]")

    def test_function_facts(self):
        fn = self.s["apply_discount"]
        self.assertEqual(fn.return_type, "float")
        self.assertEqual(fn.complexity, 3)
        self.assertEqual(fn.raises, ["ValueError"])
        self.assertEqual(fn.docstring, "Apply a percentage discount.")
        self.assertEqual({"async", "generator"} <= set(self.s["fetch"].tags), True)

    def test_class_facts(self):
        acc = self.s["Account"]
        self.assertEqual(acc.base_classes, ["Base", "Mixin", "cabc.Mapping"])
        self.assertEqual(acc.interfaces, [])
        self.assertIn("dataclass", acc.tags)
        self.assertEqual(self.s["Base"].class_keywords, {"metaclass": "Meta"})
        self.assertIn("Account.Meta", self.s)

    def test_method_kinds(self):
        self.assertIn("staticmethod", self.s["Account.make"].tags)
        self.assertIn("classmethod", self.s["Account.from_dict"].tags)
        self.assertIn("property", self.s["Account.total"].tags)
        self.assertIn("constructor", self.s["Account.__init__"].tags)
        self.assertIn("abstract", self.s["Account.run"].tags)

    def test_property_and_setter_get_distinct_ids(self):
        ids = [s.symbol_id for s in walk(self.info.symbols)]
        self.assertEqual(len(ids), len(set(ids)))

    def test_self_and_super_calls(self):
        calls = {(c.receiver, c.called_name): c for c in self.s["Account.deposit"].calls}
        self.assertTrue(calls[("self", "_validate")].is_self_call)
        init = self.s["Account.__init__"].calls
        self.assertTrue(any(c.is_super_call for c in init))

    def test_variables_kinds(self):
        kinds = {v.name: v.kind for v in self.s["Account.deposit"].variables}
        self.assertEqual(kinds["exc"], "EXCEPT")
        self.assertEqual(kinds["fh"], "WITH")
        self.assertEqual(kinds["n"], "WALRUS")
        self.assertEqual(self.s["fetch"].variables[1].kind, "LOOP")

    def test_nested_function_and_closure(self):
        self.assertIn("nested", self.s["outer.inner"].tags)
        self.assertEqual(self.s["outer"].global_declarations, ["TAX"])
        self.assertEqual(self.s["outer.inner"].nonlocal_declarations, ["count"])


class TestAuditFindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = by_name(parse_fixture("py", "mod.py"))

    def test_global_and_nonlocal_writes_do_not_create_locals(self):          # audit: PY-3
        # `count` is a real local of outer; the writes in inner rebind outer names and are recorded as such.
        self.assertEqual([v.name for v in self.s["outer"].variables if v.kind not in ("GLOBAL_WRITE", "NONLOCAL_WRITE")],
                         ["count"])
        self.assertEqual([v.kind for v in self.s["outer.inner"].variables if v.scope == "LOCAL"
                          and v.kind not in ("GLOBAL_WRITE", "NONLOCAL_WRITE")], [])

    def test_a_real_local_is_still_a_local(self):
        info = parse_source("py", "def f():\n    x = 1\n    return x\n", "a.py")
        self.assertEqual([v.name for v in by_name(info)["f"].variables], ["x"])

    def test_free_names_are_classified(self):                                # audit: PY-6
        src = (
            "import os\nfrom pkg import helper as h\nCONST = 1\n"
            "def top():\n    def inner():\n        return local_in_top, os.sep, h(), CONST, len([])\n"
            "    local_in_top = 1\n    return inner\n"
            "def uses_unknown():\n    return nothing_defines_this\n"
        )
        s = by_name(parse_source("py", src, "a.py"))
        kinds = s["top.inner"].free_name_kinds
        self.assertEqual(kinds, {"local_in_top": "CAPTURED", "os": "IMPORT", "h": "IMPORT",
                                 "CONST": "MODULE", "len": "BUILTIN"})
        self.assertEqual(s["uses_unknown"].free_name_kinds, {"nothing_defines_this": "UNRESOLVED"})

    def test_star_import_makes_unknown_names_wildcard_with_candidates(self):
        info = parse_source("py", "from lib import *\ndef f():\n    return mystery()\n", "a.py")
        f = by_name(info)["f"]
        self.assertEqual(f.free_name_kinds, {"mystery": "WILDCARD"})
        self.assertEqual(f.free_name_candidates, {"mystery": ["lib"]})

    def test_free_names_always_have_a_kind(self):
        for sym in walk(parse_fixture("py", "mod.py").symbols):
            self.assertEqual(set(sym.free_names), set(sym.free_name_kinds), sym.qualified_name)

    def test_bare_raise_names_the_caught_types(self):                        # audit: PY-2
        self.assertEqual(self.s["Account.deposit"].raises, ["ValueError", "TypeError"])
        self.assertNotIn("<re-raise>", self.s["Account.deposit"].raises)

    def test_bare_raise_in_a_bare_except_reports_nothing(self):
        info = parse_source("py", "def f():\n    try:\n        g()\n    except:\n        raise\n", "a.py")
        self.assertEqual(by_name(info)["f"].raises, [])

    def test_call_arguments_are_recorded_including_unpacking(self):          # audit: PY-7
        c = self.s["Account.from_dict"].calls[0]
        self.assertEqual((c.called_name, c.arguments, c.keyword_names), ("cls", ["**d"], ["**"]))
        info = parse_source("py", "f(1, *xs, key=2, **kw)", "a.py")
        call = info.module_calls[0]
        self.assertEqual(call.arguments, ["1", "*xs", "key=2", "**kw"])
        self.assertEqual(call.keyword_names, ["key", "**"])

    def test_long_arguments_are_clipped(self):
        info = parse_source("py", "f(" + "'x' + " * 100 + "'y')", "a.py")
        self.assertLessEqual(len(info.module_calls[0].arguments[0]), 120)

    def test_pep695_type_parameters(self):                                   # audit: PY-4
        s = by_name(parse_fixture("py", "edge.py"))
        self.assertEqual(s["generic"].type_parameters, ["T"])
        info = parse_source("py", "def f[T: int, *Ts, **P](x): ...\nclass C[K = str]: ...\n", "a.py")
        s = by_name(info)
        self.assertEqual(s["f"].type_parameters, ["T: int", "*Ts", "**P"])
        self.assertEqual(s["C"].type_parameters, ["K = str"])


class TestEdgeConstructs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = parse_fixture("py", "edge.py")
        cls.s = by_name(cls.info)

    def test_special_class_kinds(self):
        self.assertIn("enum", self.s["Color"].tags)
        self.assertIn("named_tuple", self.s["Point"].tags)
        self.assertIn("typed_dict", self.s["Opts"].tags)
        self.assertIn("protocol", self.s["Greeter"].tags)

    def test_overloads_and_conditional_definitions_get_distinct_ids(self):
        convs = [s for s in walk(self.info.symbols) if s.name == "conv"]
        self.assertEqual(len(convs), 3)
        self.assertEqual(len({s.symbol_id for s in convs}), 3)
        self.assertEqual(len([s for s in walk(self.info.symbols) if s.name == "compat"]), 2)

    def test_match_statement_counts_toward_complexity(self):
        self.assertEqual(self.s["matcher"].complexity, 4)

    def test_dynamic_calls(self):
        kinds = [(c.called_name, c.call_kind) for c in self.s["calls"].calls]
        self.assertIn((None, "DYNAMIC"), kinds)
        self.assertIn(("helper", "NAME"), kinds)

    def test_type_alias_statement(self):
        self.assertEqual(self.info.global_variables[0].kind, "TYPE_ALIAS")


class TestSyntaxErrorRecovery(unittest.TestCase):
    def test_python2_file_keeps_its_valid_functions(self):                   # audit: PY-5
        info = parse_fixture("py", "py2.py")
        self.assertIsNotNone(info.parse_error)
        self.assertIn("recovered", info.parse_error)
        self.assertIn("skipped line(s) 2", info.parse_error)
        self.assertEqual([s.name for s in info.symbols], ["old", "after_old"])
        self.assertEqual(call_names(by_name(info)["after_old"]), ["helper"])

    def test_line_numbers_are_preserved_after_repair(self):
        info = parse_source("py", "x = 1\nprint 'a'\ndef f():\n    return 2\n", "a.py")
        f = by_name(info)["f"]
        self.assertEqual((f.start_line, f.end_line), (3, 4))

    def test_block_opening_line_is_repaired_with_an_if(self):
        src = "def f():\n    try:\n        g()\n    except Exception, e:\n        h()\n    return 1\n"
        info = parse_source("py", src, "a.py")
        self.assertIn("recovered", info.parse_error or "")
        self.assertEqual(sorted(call_names(by_name(info)["f"])), ["g", "h"])

    def test_hopeless_file_still_reports_failure_with_no_symbols(self):
        info = parse_source("py", "def (:\n", "a.py")
        self.assertIsNotNone(info.parse_error)
        self.assertEqual(info.symbols, [])

    def test_repair_limit(self):
        src = "".join(f"print {i}\n" for i in range(60)) + "def f():\n    return 1\n"
        info = parse_source("py", src, "a.py")
        self.assertIsNotNone(info.parse_error)             # too many errors: not silently accepted

    def test_clean_file_has_no_error(self):
        self.assertIsNone(parse_source("py", "def f():\n    return 1\n", "a.py").parse_error)

    def test_null_bytes_do_not_crash(self):
        info = parse_source("py", "x = 1\x00\n", "a.py")
        self.assertIsNotNone(info.parse_error)


class TestUnicodeAndWindows(unittest.TestCase):
    def test_crlf_and_non_ascii(self):
        info = parse_source("py", "def café():\r\n    s = '€€'\r\n    return len(s)\r\n", "a.py")
        fn = by_name(info)["café"]
        self.assertEqual((fn.start_line, fn.end_line), (1, 3))
        self.assertEqual(call_names(fn), ["len"])

    def test_all_calls_helper_sanity(self):
        info = parse_source("py", "a()\ndef f():\n    b()\n", "a.py")
        self.assertEqual(sorted(c.called_name for c in all_calls(info)), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
