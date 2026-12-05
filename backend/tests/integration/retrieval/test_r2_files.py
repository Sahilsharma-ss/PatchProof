"""R2: file listing, directory navigation and file metadata."""
import pytest
from sqlalchemy import select as sa_select

from app.retrieval import InvalidArgument, NotFound, SnapshotNotReady, RetrievalService, authorize_repository, read_transaction
from database.models.snapshot import Snapshot
from tests.integration.retrieval.helpers import (BETA_TREE, StatementCounter, add_file, add_pr_snapshot, add_repo,
                                                 ingest_repo, link, service, url)

TREE = {
    "src/app.py": "def run():\n    return 1\n",
    "src/util/helpers.py": "def helper():\n    return 2\n",
    "src/util/deep/inner.py": "def inner():\n    return 3\n",
    "src/util_old/x.py": "def old():\n    return 4\n",            # `src/util` must not match this
    "src2/other.py": "def other():\n    return 5\n",              # `src` must not match this
    "tests/test_app.py": "def test_run():\n    assert True\n",
    "my_mod.py": "def under_score():\n    return 6\n",
    "50%off.py": "def percent():\n    return 7\n",
    "ünï/文件.py": "def unicode_fn():\n    return 8\n",
    "main.js": "export function main() { return 9; }\n",
    "Hello.java": "class Hello { void greet() {} }\n",
}


WILD = {
    "my_dir/a.py": "def a():\n    return 1\n",
    "myXdir/b.py": "def b():\n    return 2\n",            # `_` in `my_dir` must not match this
    "a%b/c.py": "def c():\n    return 3\n",
    "aXXb/d.py": "def d():\n    return 4\n",               # `%` in `a%b` must not match this
}


@pytest.fixture()
def treed(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, TREE, "treed")


@pytest.fixture()
def wild(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, WILD, "wild")


def names(entries):
    return [e.path for e in entries]


# ------------------------------------------------------------------- list_files

def test_list_files_returns_everything_in_a_stable_order(db, real):
    with read_transaction(db):
        env = service(db, real.alice, real.alpha).list_files()
    assert names(env.data) == ["bad.py", "checkout.py", "legacy.py", "pricing.py", "tests/test_pricing.py", "view.jsx"]
    assert env.page.has_more is False and env.snapshot.commit_sha == real.alpha.head()
    f = {e.path: e for e in env.data}["pricing.py"]
    assert (f.name, f.extension, f.language, f.is_test) == ("pricing.py", ".py", "python", False)
    assert f.line_count == 7 and f.size_bytes > 0 and len(f.blob_sha) == 40 and f.parse.complete
    assert {e.path: e.is_test for e in env.data}["tests/test_pricing.py"] is True


def test_list_files_filters(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        assert names(svc.list_files(language="javascript").data) == ["view.jsx"]
        assert names(svc.list_files(parse_status="FAILED").data) == ["bad.py"]
        assert names(svc.list_files(parse_status="PARTIAL").data) == ["legacy.py", "view.jsx"]
        assert names(svc.list_files(is_test=True).data) == ["tests/test_pricing.py"]
        assert len(svc.list_files(is_test=False).data) == 5
        assert names(svc.list_files(path_prefix="tests").data) == ["tests/test_pricing.py"]
        assert names(svc.list_files(q="PRIC").data) == ["pricing.py", "tests/test_pricing.py"]   # case-insensitive
        assert names(svc.list_files(language="python", parse_status="PARSED", q="check").data) == ["checkout.py"]
        assert svc.list_files(language="cobol").data == []


def test_prefix_matches_directories_not_name_prefixes(db, real, treed):
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        # Order follows the database collation (stable per database, not identical across platforms),
        # so compare as sets here and check stability separately.
        assert sorted(names(svc.list_files(path_prefix="src").data)) == [
            "src/app.py", "src/util/deep/inner.py", "src/util/helpers.py", "src/util_old/x.py"]
        assert sorted(names(svc.list_files(path_prefix="src/util").data)) == ["src/util/deep/inner.py", "src/util/helpers.py"]
        assert names(svc.list_files(path_prefix="src/util/").data) == names(svc.list_files(path_prefix="src/util").data)
        assert names(svc.list_files(path_prefix="src2").data) == ["src2/other.py"]
        assert svc.list_files(path_prefix="sr").data == []                     # not a directory


def test_wildcards_in_directory_names_are_literal(db, real, wild):
    with read_transaction(db):
        svc = service(db, real.alice, wild)
        assert names(svc.list_files(path_prefix="my_dir").data) == ["my_dir/a.py"]
        assert names(svc.list_files(path_prefix="a%b").data) == ["a%b/c.py"]
        tree = svc.get_directory().data
        assert {n.name: n.file_count for n in tree.directories} == {"a%b": 1, "aXXb": 1, "my_dir": 1, "myXdir": 1}
        assert names(svc.get_directory("my_dir").data.files) == ["my_dir/a.py"]
        assert names(svc.get_directory("a%b").data.files) == ["a%b/c.py"]
        for wrong in ("my_di", "a%", "%", "_"):
            with pytest.raises(NotFound):
                svc.get_directory(wrong)


def test_like_wildcards_in_input_are_literal(db, real, treed):
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        assert names(svc.list_files(q="%").data) == ["50%off.py"]               # only the file that really has '%'
        assert sorted(names(svc.list_files(q="_").data)) == ["my_mod.py", "src/util_old/x.py", "tests/test_app.py"]
        assert names(svc.list_files(q="50%off").data) == ["50%off.py"]
        assert svc.list_files(q="m_d").data == []                              # '_' is not "any character"
        assert names(svc.list_files(path_prefix="ünï").data) == ["ünï/文件.py"]
        assert names(svc.list_files(q="文件").data) == ["ünï/文件.py"]


def test_ordering_is_repeatable(db, real, treed):
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        runs = [names(svc.list_files(limit=200).data) for _ in range(3)]
        trees = [[n.name for n in svc.get_directory("src").data.directories] for _ in range(3)]
    assert runs[0] == runs[1] == runs[2] and trees[0] == trees[1] == trees[2]


def test_list_files_pagination_is_consistent(db, real, treed):
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        everything = names(svc.list_files(limit=200).data)
        pages, offset = [], 0
        while True:
            env = svc.list_files(limit=4, offset=offset)
            pages += names(env.data)
            if not env.page.has_more:
                break
            offset += 4
    assert pages == everything and len(everything) == len(TREE)
    assert len(set(pages)) == len(pages)                                       # no duplicates, no gaps


def test_list_files_rejects_bad_input(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        for kwargs in (dict(parse_status="WEIRD"), dict(parse_status="parsed"), dict(is_test="yes"),
                       dict(language=""), dict(language="x" * 41), dict(language=5), dict(q="x" * 101),
                       dict(q="a\x00b"), dict(q=5), dict(path_prefix="../x"), dict(path_prefix="/abs"),
                       dict(path_prefix="a//b"), dict(limit=0), dict(offset=-1)):
            with pytest.raises(InvalidArgument):
                svc.list_files(**kwargs)
        assert len(svc.list_files(q="   ").data) == 6                            # blank query = no filter


def test_files_of_two_repositories_never_mix(db, real):
    with read_transaction(db):
        a = {e.path: e for e in service(db, real.alice, real.alpha).list_files().data}
        b = {e.path: e for e in service(db, real.bob, real.beta).list_files().data}
    assert list(b) == ["pricing.py"] and len(a) == 6
    assert a["pricing.py"].blob_sha != b["pricing.py"].blob_sha                # same name, different content


def test_empty_repository_lists_nothing(db, world):
    with read_transaction(db):
        svc = RetrievalService(db, authorize_repository(db, world.alice, world.repo_a.github_repo_id))
        assert svc.list_files().data == []
        listing = svc.get_directory().data
    assert (listing.path, listing.directories, listing.files) == ("", [], [])


def test_files_require_a_ready_snapshot(db, real, tmp_path):
    broken = ingest_repo(db, tmp_path, real.alice, {"a.py": "x = 1\n"}, "brk", clone_url=str(tmp_path / "nope"))
    with read_transaction(db), pytest.raises(SnapshotNotReady):
        service(db, real.alice, broken).list_files()


# ----------------------------------------------------------------------- tree

def test_root_directory_listing(db, real, treed):
    with read_transaction(db):
        env = service(db, real.alice, treed).get_directory()
    d = env.data
    assert d.path == ""
    assert [(n.name, n.path, n.file_count) for n in d.directories] == [
        ("src", "src", 4), ("src2", "src2", 1), ("tests", "tests", 1), ("ünï", "ünï", 1)]
    assert names(d.files) == ["50%off.py", "Hello.java", "main.js", "my_mod.py"]
    assert env.page.returned == 8 and env.page.has_more is False


def test_nested_directory_listing(db, real, treed):
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        src = svc.get_directory("src").data
        util = svc.get_directory("src/util/").data                              # trailing slash accepted
        deep = svc.get_directory("src/util/deep").data
    assert [(n.name, n.file_count) for n in src.directories] == [("util", 2), ("util_old", 1)]
    assert names(src.files) == ["src/app.py"]
    assert [(n.path, n.file_count) for n in util.directories] == [("src/util/deep", 1)]
    assert names(util.files) == ["src/util/helpers.py"] and util.path == "src/util"
    assert deep.directories == [] and names(deep.files) == ["src/util/deep/inner.py"]


def test_directory_errors(db, real, treed):
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        for missing in ("nope", "src/missing", "src/app.py", "SRC", "sr"):      # a file, wrong case, partial name
            with pytest.raises(NotFound, match="Directory not found"):
                svc.get_directory(missing)
        for bad in ("..", "../x", "/etc", "a//b", "a\\b", "a\x00b"):
            with pytest.raises(InvalidArgument):
                svc.get_directory(bad)


def test_directory_entries_carry_parse_quality(db, real):
    with read_transaction(db):
        d = service(db, real.alice, real.alpha).get_directory().data
    by_name = {f.name: f for f in d.files}
    assert by_name["legacy.py"].parse.status == "PARTIAL" and not by_name["legacy.py"].parse.complete
    assert by_name["bad.py"].parse.status == "FAILED" and by_name["pricing.py"].parse.complete


def test_directory_pagination(db, real, treed):
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        first = svc.get_directory(limit=3)
        second = svc.get_directory(limit=3, offset=3)
        third = svc.get_directory(limit=3, offset=6)
    page = lambda env: ([n.name for n in env.data.directories], [f.name for f in env.data.files])   # noqa: E731
    assert page(first) == (["src", "src2", "tests"], [])                          # directories come first...
    assert page(second) == (["ünï"], ["50%off.py", "Hello.java"])                 # ...then files, across pages
    assert page(third) == ([], ["main.js", "my_mod.py"])
    assert first.page.has_more and second.page.has_more and not third.page.has_more
    assert first.page.returned == 3 and third.page.returned == 2


def test_directory_counts_do_not_include_other_snapshots_or_repositories(db, real, treed):
    main = db.scalar(sa_select(Snapshot).where(Snapshot.repo_id == treed.repo_id, Snapshot.kind == "MAIN"))
    pr = add_pr_snapshot(db, treed.repo, main)
    add_file(db, pr, "src/pr_added.py")
    add_file(db, pr, "pr_root.py")
    add_file(db, pr, "main.js", language="javascript", parse_status="FAILED", parse_error="pr version")
    db.commit()
    with read_transaction(db):
        svc = service(db, real.alice, treed)
        root = svc.get_directory().data
        src = svc.get_directory("src").data
        files = names(svc.list_files().data)
    assert {n.name: n.file_count for n in root.directories}["src"] == 4
    assert "pr_root.py" not in names(root.files) and "pr_root.py" not in files
    assert "src/pr_added.py" not in names(src.files)
    mains = [f for f in root.files if f.path == "main.js"]
    assert len(mains) == 1 and mains[0].parse.status == "PARSED"                   # MAIN's row, not the PR's


# ------------------------------------------------------------------ file detail

def test_file_detail(db, real):
    with read_transaction(db):
        env = service(db, real.alice, real.alpha).get_file("pricing.py")
    d = env.data
    assert d.path == "pricing.py" and d.language == "python" and d.parse.complete
    assert d.symbol_count == 3 and d.import_count == 0 and d.call_count == 1       # apply_discount, Cart, Cart.total; sum()
    assert d.encoding == "utf-8" and d.exports == [] and d.has_main is False
    assert env.snapshot.commit_sha == real.alpha.head()
    with read_transaction(db):
        checkout = service(db, real.alice, real.alpha).get_file("checkout.py").data
    assert (checkout.symbol_count, checkout.import_count, checkout.call_count) == (1, 1, 1)


def test_file_detail_exports_for_javascript(db, real):
    with read_transaction(db):
        d = service(db, real.alice, real.alpha).get_file("view.jsx").data
    assert d.parse.status == "PARTIAL" and "syntax" in d.parse.message.lower() or "Syntax" in d.parse.message
    assert d.exports == ["Ok", "Label", "AfterBroken"] and d.export_targets["Ok"] == "Ok"
    assert d.symbol_count == 3 and d.call_count >= 1                              # data recovered from the PARTIAL file


def test_failed_file_has_no_extracted_data(db, real):
    with read_transaction(db):
        d = service(db, real.alice, real.alpha).get_file("bad.py").data
    assert d.parse.status == "FAILED" and d.parse.message and not d.parse.complete
    assert (d.symbol_count, d.import_count, d.call_count) == (0, 0, 0)
    # The blob sha of the bytes that failed is recorded (the retry policy needs it to tell 'same bytes' from 'changed');
    # it is file metadata, not extracted data.
    assert d.blob_sha


def test_file_detail_misses_and_bad_paths(db, real):
    with read_transaction(db):
        svc = service(db, real.alice, real.alpha)
        for missing in ("nope.py", "Pricing.py", "tests", "tests/", "pricing.py "):
            with pytest.raises((NotFound, InvalidArgument)):
                svc.get_file(missing)
        for bad in ("", "../x", "/pricing.py", "a/../pricing.py", "./pricing.py", "a\x00", None, 5):
            with pytest.raises(InvalidArgument):
                svc.get_file(bad)


def test_same_path_in_another_repository_is_not_visible(db, real):
    with read_transaction(db):
        beta = service(db, real.bob, real.beta).get_file("pricing.py").data
        with pytest.raises(NotFound):
            service(db, real.bob, real.beta).get_file("checkout.py")                # exists only in alpha
    assert beta.symbol_count == 1 and beta.line_count == 2


def test_pr_only_file_is_not_found_through_main(db, real):
    main = db.scalar(sa_select(Snapshot).where(Snapshot.repo_id == real.alpha.repo_id, Snapshot.kind == "MAIN"))
    pr = add_pr_snapshot(db, real.alpha.repo, main)
    add_file(db, pr, "only_in_pr.py")
    db.commit()
    with read_transaction(db), pytest.raises(NotFound):
        service(db, real.alice, real.alpha).get_file("only_in_pr.py")


# --------------------------------------------------------------- query budget

def test_query_counts_are_constant(db, engine, real, treed, tmp_path):
    tree = {f"d{i % 5}/m{i}.py": f"def f{i}():\n    return 1\n" for i in range(60)}
    tree["top_level.py"] = "def top():\n    return 0\n"                              # a root file, like `treed` has
    big = ingest_repo(db, tmp_path, real.alice, tree, "bigf")

    def measure(ing):
        with read_transaction(db):
            svc = service(db, real.alice, ing)
            out = []
            for fn in (lambda: svc.list_files(limit=50), lambda: svc.get_directory(),
                       lambda: svc.get_file(sorted(e.path for e in svc.list_files(limit=1).data)[0])):
                with StatementCounter(engine) as c:
                    fn()
                out.append(c.count)
        return tuple(out)

    small, large = measure(treed), measure(big)
    print(f"query counts (list_files, directory, file): small {small}, large {large}")
    assert small == large
    assert small[0] <= 2 and small[1] <= 3 and small[2] <= 5                        # includes scope and the nested list


# ----------------------------------------------------------------------- HTTP

def test_http_files_contract(client, real, treed):
    r = client.alice.get(url(treed, "files?language=python&limit=2&offset=1"))
    body = r.json()
    assert r.status_code == 200 and body["page"]["limit"] == 2 and body["page"]["has_more"] is True
    assert set(body["data"][0]) == {"path", "name", "extension", "language", "size_bytes", "line_count", "is_test",
                                    "module_name", "package_name", "blob_sha", "parse"}
    assert body["data"][0]["parse"] == {"status": "PARSED", "complete": True, "message": None}


def test_http_tree_and_file_with_unusual_paths(client, real, treed):
    tree = client.alice.get(url(treed, "tree?path=src/util")).json()["data"]
    assert [d["path"] for d in tree["directories"]] == ["src/util/deep"]
    assert client.alice.get(url(treed, "file?path=ünï/文件.py")).json()["data"]["language"] == "python"
    pct = client.alice.get(url(treed, "file"), params={"path": "50%off.py"})
    assert pct.status_code == 200 and pct.json()["data"]["path"] == "50%off.py"
    assert client.alice.get(url(treed, "tree?path=ünï")).status_code == 200


def test_http_errors_and_isolation(client, real, treed):
    assert client.anon.get(url(treed, "files")).status_code == 401
    assert client.anon.get(url(treed, "file?path=main.js")).status_code == 401
    for tail in ("files", "tree", "file?path=main.js"):
        r = client.bob.get(url(treed, tail))
        assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND", tail
    assert client.alice.get(url(treed, "file")).status_code == 422                 # path is required
    for bad in ("../etc/passwd", "/etc/passwd", "a/../main.js", "main.js\x00"):
        r = client.alice.get(url(treed, "file"), params={"path": bad})
        assert r.status_code == 422 and r.json()["code"] == "INVALID_ARGUMENT", repr(bad)
    assert client.alice.get(url(treed, "file?path=missing.py")).status_code == 404
    assert client.alice.get(url(treed, "tree?path=missing")).status_code == 404
    assert client.alice.get(url(treed, "files?parse_status=NOPE")).status_code == 422
    assert client.alice.get(url(treed, "files?is_test=maybe")).status_code == 422
