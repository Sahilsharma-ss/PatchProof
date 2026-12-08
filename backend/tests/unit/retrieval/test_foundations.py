"""R0 unit tests: limits, path validation, errors, pagination and schemas (no database)."""
import unittest

from app.retrieval import errors, limits
from app.retrieval.pagination import make_page
from app.retrieval.paths import normalize_dir_path, normalize_file_path
from app.retrieval.schemas import Envelope, PageInfo, ParseQuality, SnapshotRef


class TestValidatePage(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(limits.validate_page(None, None), (limits.DEFAULT_PAGE_SIZE, 0))

    def test_limit_is_clamped_not_rejected_above_the_maximum(self):
        self.assertEqual(limits.validate_page(10_000, 0)[0], limits.MAX_PAGE_SIZE)
        self.assertEqual(limits.validate_page(limits.MAX_PAGE_SIZE, 5), (limits.MAX_PAGE_SIZE, 5))

    def test_bad_limits_are_rejected(self):
        for bad in (0, -1, "10", 1.5, True, [], {}):
            with self.assertRaises(errors.InvalidArgument, msg=repr(bad)):
                limits.validate_page(bad, 0)

    def test_bad_offsets_are_rejected(self):
        for bad in (-1, "0", 0.0, False, limits.MAX_OFFSET + 1):
            with self.assertRaises(errors.InvalidArgument, msg=repr(bad)):
                limits.validate_page(10, bad)

    def test_offset_at_the_cap_is_allowed(self):
        self.assertEqual(limits.validate_page(10, limits.MAX_OFFSET), (10, limits.MAX_OFFSET))


class TestFilePaths(unittest.TestCase):
    def test_accepts_normal_paths(self):
        for p in ("a.py", "src/app/main.py", "dir with space/f.js", "ünï/文件.java", "a/b.c.d/e", ".github/workflows/ci.yml"):
            self.assertEqual(normalize_file_path(p), p)

    def test_rejects_traversal_and_odd_shapes(self):
        bad = ["", "/", "/etc/passwd", "../x", "a/../b", "a/..", "./a", "a/./b", "a//b", "a/", "a\\b",
               "C:\\x", "C:/x", "a\x00b", "a\nb", "a\tb", "a\x7fb", "x" * 5000]
        for p in bad:
            with self.assertRaises(errors.InvalidArgument, msg=repr(p)):
                normalize_file_path(p)

    def test_rejects_non_strings(self):
        for p in (None, 1, b"a", ["a"]):
            with self.assertRaises(errors.InvalidArgument):
                normalize_file_path(p)

    def test_dotfiles_and_double_dots_inside_names_are_fine(self):
        for p in (".env.example", "a..b", "...", "a/...b"):
            self.assertEqual(normalize_file_path(p), p)


class TestDirPaths(unittest.TestCase):
    def test_root_forms(self):
        for p in (None, ""):
            self.assertEqual(normalize_dir_path(p), "")

    def test_trailing_slash_is_removed(self):
        self.assertEqual(normalize_dir_path("src/app/"), "src/app")
        self.assertEqual(normalize_dir_path("src"), "src")

    def test_still_rejects_traversal(self):
        for p in ("..", "../a", "a/../b", "/abs", "a//b", "a\\b"):
            with self.assertRaises(errors.InvalidArgument, msg=repr(p)):
                normalize_dir_path(p)


class TestErrors(unittest.TestCase):
    def test_codes_and_statuses(self):
        table = {errors.NotFound: (404, "NOT_FOUND"), errors.InvalidArgument: (422, "INVALID_ARGUMENT"),
                 errors.SourceTooLarge: (413, "SOURCE_TOO_LARGE")}
        for cls, (status, code) in table.items():
            e = cls("x")
            self.assertEqual((e.http_status, e.code), (status, code))

    def test_snapshot_not_ready_carries_the_state(self):
        e = errors.SnapshotNotReady("BUILDING")
        self.assertEqual((e.http_status, e.code), (409, "SNAPSHOT_NOT_READY"))
        self.assertEqual(e.to_dict()["state"], "BUILDING")

    def test_source_unavailable_carries_the_reason(self):
        e = errors.SourceUnavailable("OBJECT_MISSING")
        self.assertEqual(e.to_dict()["reason"], "OBJECT_MISSING")
        self.assertEqual(e.http_status, 409)

    def test_response_body_keeps_the_existing_detail_field(self):
        body = errors.NotFound("Repository not found.").to_dict()
        self.assertEqual(body, {"detail": "Repository not found.", "code": "NOT_FOUND"})


class TestPagination(unittest.TestCase):
    def test_extra_row_means_more(self):
        rows, page = make_page(list(range(6)), limit=5, offset=0)
        self.assertEqual((rows, page.has_more, page.returned), ([0, 1, 2, 3, 4], True, 5))

    def test_exact_fit_has_no_more(self):
        rows, page = make_page(list(range(5)), limit=5, offset=10)
        self.assertEqual((len(rows), page.has_more, page.offset), (5, False, 10))

    def test_empty_page(self):
        rows, page = make_page([], limit=5, offset=0)
        self.assertEqual((rows, page.has_more, page.returned, page.total), ([], False, 0, None))


class TestSchemas(unittest.TestCase):
    def test_parse_quality(self):
        self.assertTrue(ParseQuality.of("PARSED", None).complete)
        partial = ParseQuality.of("PARTIAL", "SyntaxError near line 3")
        self.assertFalse(partial.complete)
        self.assertEqual(partial.message, "SyntaxError near line 3")
        self.assertFalse(ParseQuality.of("FAILED", "boom").complete)

    def test_unknown_status_is_rejected(self):
        with self.assertRaises(Exception):
            ParseQuality.of("WEIRD", None)

    def test_extra_fields_are_forbidden(self):
        with self.assertRaises(Exception):
            PageInfo(limit=1, offset=0, returned=0, has_more=False, surprise=1)

    def test_envelope_serialises(self):
        env = Envelope[list](snapshot=SnapshotRef(kind="MAIN", status="READY", commit_sha="a" * 40),
                             data=[1, 2], page=PageInfo(limit=2, offset=0, returned=2, has_more=False))
        dumped = env.model_dump(mode="json")
        self.assertEqual(dumped["snapshot"]["kind"], "MAIN")
        self.assertEqual(dumped["data"], [1, 2])
        self.assertIsNone(dumped["page"]["total"])


class TestSymbolHelpers(unittest.TestCase):
    def test_definition_index_comes_from_the_parser_id_suffix(self):
        from app.retrieval.queries.symbols import definition_index
        cases = {"a.py::f": 0, "a.py::f#1": 1, "a.py::f#12": 12, "a.js::Account.#audit": 0,
                 "a.js::Account.#audit#2": 2, None: 0, "": 0, "weird#": 0}
        for pid, expected in cases.items():
            self.assertEqual(definition_index(pid), expected, pid)

    def test_metadata_is_an_allow_list_with_enforced_types(self):
        from app.retrieval.queries.symbols import metadata_of
        m = metadata_of({"tags": ["a", 5], "decorators": "not-a-list", "free_name_kinds": {"x": "BUILTIN", 3: 4},
                         "free_name_candidates": {"y": ["m"], "z": "bad"}, "secret_internal": {"k": 1},
                         "interfaces": None, "exported_as": ["x"]})
        self.assertEqual(m.tags, ["a", "5"])
        self.assertEqual(m.decorators, [])
        self.assertEqual(m.free_name_kinds, {"x": "BUILTIN", "3": "4"})
        self.assertEqual(m.free_name_candidates, {"y": ["m"], "z": []})
        self.assertEqual((m.interfaces, m.exported_as), ([], ["x"]))
        self.assertFalse(hasattr(m, "secret_internal"))

    def test_metadata_tolerates_missing_or_malformed_extra(self):
        from app.retrieval.queries.symbols import metadata_of
        for extra in (None, [], "x", 5, {}):
            self.assertEqual(metadata_of(extra).tags, [])


if __name__ == "__main__":
    unittest.main()
