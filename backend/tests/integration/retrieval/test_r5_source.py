"""R5: source from Git at the indexed commit, line-granular, with explicit failure reasons."""
import shutil
import subprocess

import pytest
from sqlalchemy import update

from app.retrieval import InvalidArgument, NotFound, limits, read_transaction
from app.retrieval.errors import SourceUnavailable
from app.retrieval.git_source import GitSourceReader
from database.models.file import File
from database.models.symbol import Symbol
from tests.integration.retrieval.helpers import (StatementCounter, add_file, add_pr_snapshot, add_symbol, commit_all,
                                                 git, ingest_repo, service, url, write_files)

PY = (
    "import functools\n"                                   # 1
    "\n"                                                    # 2
    "@functools.cache\n"                                    # 3
    "def cached(x):\n"                                      # 4
    "    return x\n"                                        # 5
    "\n"                                                    # 6
    "class Outer:\n"                                        # 7
    "    def method(self):\n"                               # 8
    "        return 1\n"                                    # 9
    "\n"                                                    # 10
    "    def other(self):\n"                                # 11
    "        return 2\n"                                    # 12
)
SRC_TREE = {
    "mod.py": PY.encode(),
    "crlf.py": b"def a():\r\n    return 1\r\n\r\ndef b():\r\n    return 2\r\n",
    "cr.py": b"def a():\r    return 1\rdef b():\r    return 2\r",
    "uni.py": "def a():\n    return '  sep é€'\n\ndef b():\n    return 2\n".encode(),
    "app.js": b"function one(){\r\n  return 1;\r\n}\r\nfunction two(){ return 2; }\r\n",
    "latin.py": "def café():\n    return 'naïve'\n".encode("latin-1"),
    "bad.py": b"def ok():\n    return 1\n\nprint 'old python 2'\n\ndef also_ok():\n    return 2\n",
    "empty.py": b"",
    "big.py": ("def big():\n" + "".join(f"    x{i} = {i}\n" for i in range(12)) + "    return 0\n").encode(),
    "noeol.py": b"def z():\n    return 9",
}


@pytest.fixture()
def src(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, SRC_TREE, "src")


def sym(svc, path, qname):
    return [s for s in svc.list_file_symbols(path).data.symbols if s.qualified_name == qname][0].symbol_id


def get(db, real, src, path, **kw):
    with read_transaction(db):
        return service(db, real.alice, src).get_file_source(path, **kw)


def sget(db, real, src, path, qname, **kw):
    with read_transaction(db):
        svc = service(db, real.alice, src)
        return svc.get_symbol_source(sym(svc, path, qname), **kw)


# ------------------------------------------------------------------------------------------ files

def test_whole_file_and_provenance(db, real, src):
    env = get(db, real, src, "mod.py")
    d = env.data
    assert d.line_granular is True and d.text == PY and d.integrity == "VERIFIED"
    assert (d.start_line, d.end_line, d.total_lines) == (1, 12, 12)
    assert (d.truncated, d.lines_omitted) == (False, 0)
    assert d.commit_sha == src.head() == env.snapshot.commit_sha
    assert d.blob_sha == git(src.source, "rev-parse", "HEAD:mod.py")
    assert d.line_rule == "python" and d.encoding == "utf-8" and d.parse.complete


def test_range_reports_requested_and_returned(db, real, src):
    d = get(db, real, src, "mod.py", start_line=7, end_line=9).data
    assert d.text == "class Outer:\n    def method(self):\n        return 1\n"
    assert (d.requested_start_line, d.requested_end_line, d.start_line, d.end_line) == (7, 9, 7, 9)
    d = get(db, real, src, "mod.py", start_line=11, end_line=500).data       # end beyond EOF is clamped
    assert (d.start_line, d.end_line, d.requested_end_line, d.truncated) == (11, 12, 500, False)
    d = get(db, real, src, "mod.py", start_line=12).data
    assert d.text == "        return 2\n" and d.requested_end_line is None


def test_line_limit_truncates_and_says_so(db, real, src, monkeypatch):
    monkeypatch.setattr(limits, "SOURCE_MAX_LINES", 5)
    d = get(db, real, src, "mod.py", start_line=2).data
    assert (d.start_line, d.end_line, d.truncated, d.lines_omitted) == (2, 6, True, 6)
    assert d.text.count("\n") == 5 and d.total_lines == 12


def test_byte_limit_truncates_at_a_line_boundary(db, real, src, monkeypatch):
    monkeypatch.setattr(limits, "SOURCE_HARD_BYTES", 40)
    d = get(db, real, src, "mod.py").data
    assert d.truncated and d.lines_omitted > 0 and d.text.endswith("\n")
    assert len(d.text.encode()) <= 40 and d.end_line == d.start_line + d.text.count("\n") - 1


def test_invalid_ranges(db, real, src):
    for kw in ({"start_line": 0}, {"start_line": -1}, {"start_line": 5, "end_line": 4}, {"end_line": 0},
               {"start_line": 13}, {"start_line": True}, {"start_line": "1"}):
        with pytest.raises(InvalidArgument):
            get(db, real, src, "mod.py", **kw)


def test_empty_file_and_missing_final_newline(db, real, src):
    d = get(db, real, src, "empty.py").data
    assert (d.text, d.total_lines, d.end_line, d.truncated) == ("", 0, 0, False)
    d = get(db, real, src, "noeol.py").data
    assert d.total_lines == 2 and d.text.endswith("return 9")


def test_unknown_or_unsafe_path(db, real, src):
    for p in ("nope.py", "../mod.py", "/mod.py", "a\\b", ""):
        with pytest.raises((NotFound, InvalidArgument)):
            get(db, real, src, p)


# ------------------------------------------------------------------------------- line endings, text

def test_crlf_cr_and_unicode_line_numbers_match_the_extractor(db, real, src):
    # CRLF Python: text keeps the original terminators
    d = sget(db, real, src, "crlf.py", qname="b").data
    assert d.text == "def b():\r\n    return 2\r\n" and d.symbol_start_line == 4
    # lone CR is a line break for Python
    d = sget(db, real, src, "cr.py", qname="b").data
    assert d.text == "def b():\r    return 2\r" and d.symbol_start_line == 3
    # U+2028 is not a line break, and non-ASCII text round-trips
    d = sget(db, real, src, "uni.py", qname="b").data
    assert d.text == "def b():\n    return 2\n" and d.symbol_start_line == 4
    assert "  sep é€" in get(db, real, src, "uni.py").data.text


def test_javascript_uses_lf_rule_with_crlf_content(db, real, src):
    d = sget(db, real, src, "app.js", qname="two").data
    assert d.text == "function two(){ return 2; }\r\n" and d.line_rule == "lf"
    d = sget(db, real, src, "app.js", qname="one").data
    assert d.text == "function one(){\r\n  return 1;\r\n}\r\n" and (d.symbol_start_line, d.symbol_end_line) == (1, 3)


def test_non_utf8_file_is_decoded_like_the_extractor_and_flagged_lossy(db, real, src):
    """The scanner decodes non-UTF-8 bytes as UTF-8 with replacement; source must say so, not pretend."""
    d = get(db, real, src, "latin.py").data
    assert d.encoding.startswith("utf-8") and d.decoding_lossy is True and "\ufffd" in d.text
    assert get(db, real, src, "mod.py").data.decoding_lossy is False
    assert get(db, real, src, "uni.py").data.decoding_lossy is False


# -------------------------------------------------------------------------------------- symbol source

def test_symbol_source_nested_and_decorated(db, real, src):
    d = sget(db, real, src, "mod.py", "Outer.method").data
    assert d.text == "    def method(self):\n        return 1\n"
    assert (d.symbol_start_line, d.symbol_end_line, d.start_line, d.end_line) == (8, 9, 8, 9)
    d = sget(db, real, src, "mod.py", "Outer").data
    assert d.start_line == 7 and d.end_line == 12 and "def other" in d.text           # parent includes children
    d = sget(db, real, src, "mod.py", "cached").data
    assert d.text.startswith("@functools.cache\n") and d.symbol_start_line == 3       # decorators included
    assert d.qualified_name == "cached" and d.symbol_type == "FUNCTION" and d.line_granular


def test_symbol_context_lines_and_clamping(db, real, src):
    d = sget(db, real, src, "mod.py", "Outer.method", context_lines=2).data
    assert (d.start_line, d.end_line, d.context_before, d.context_after) == (6, 11, 2, 2)
    assert (d.symbol_start_line, d.symbol_end_line) == (8, 9)
    d = sget(db, real, src, "mod.py", "Outer.other", context_lines=50).data           # clamped at file edges
    assert (d.end_line, d.context_after) == (12, 0) and d.start_line == 1
    with pytest.raises(InvalidArgument):
        sget(db, real, src, "mod.py", "Outer.method", context_lines=51)
    with pytest.raises(InvalidArgument):
        sget(db, real, src, "mod.py", "Outer.method", context_lines=-1)


def test_symbol_line_cap_truncates_the_symbol_not_the_context(db, real, src, monkeypatch):
    monkeypatch.setattr(limits, "SYMBOL_SOURCE_MAX_LINES", 4)
    d = sget(db, real, src, "big.py", "big", context_lines=3).data
    assert (d.symbol_start_line, d.symbol_end_line) == (1, 14)
    assert d.truncated and d.lines_omitted == 10 and (d.start_line, d.end_line) == (1, 4)
    assert d.context_after == 0 and d.text.count("\n") == 4


def test_partial_file_symbols_carry_the_warning(db, real, src):
    d = sget(db, real, src, "bad.py", "also_ok").data
    assert d.text == "def also_ok():\n    return 2\n"
    assert d.parse.status == "PARTIAL" and d.parse.complete is False


def test_symbol_without_range_or_beyond_the_file(db, real, src):
    with read_transaction(db):
        svc = service(db, real.alice, src)
        sid = sym(svc, "mod.py", "Outer.method")
    db.execute(update(Symbol).where(Symbol.symbol_id == sid).values(end_line=999))
    db.commit()
    with pytest.raises(SourceUnavailable) as e:
        with read_transaction(db):
            service(db, real.alice, src).get_symbol_source(sid)
    assert e.value.details["reason"] == "LINES_OUT_OF_RANGE"
    db.execute(update(Symbol).where(Symbol.symbol_id == sid).values(start_line=None))
    db.commit()
    with pytest.raises(SourceUnavailable) as e:
        with read_transaction(db):
            service(db, real.alice, src).get_symbol_source(sid)
    assert e.value.details["reason"] == "NO_LINE_RANGE"


# -------------------------------------------------------------------- Git is the source, not the disk

def test_reads_the_indexed_commit_not_the_working_directory_or_newer_commits(db, real, src):
    old_head = src.head()
    (src.workspace / "mod.py").write_text("DIRTY\n")                  # workspace edited behind our back
    write_files(src.source, {"mod.py": "def changed():\n    pass\n"})
    commit_all(src.source, "newer")                                  # upstream moved, not yet re-indexed
    d = get(db, real, src, "mod.py").data
    assert d.text == PY and d.commit_sha == old_head and d.integrity == "VERIFIED"
    src.ingest_again()                                               # now index the new commit
    db.expire_all()
    d = get(db, real, src, "mod.py").data
    assert d.text == "def changed():\n    pass\n" and d.commit_sha == src.head() != old_head


def test_indexed_commits_are_pinned(db, real, src):
    sha = src.head()
    assert git(src.workspace, "rev-parse", f"refs/patchproof/indexed/{sha}") == sha


def test_old_indexed_commit_survives_upstream_history_rewrite_and_gc(db, real, src):
    old = src.head()
    git(src.source, "checkout", "-q", "--orphan", "rewritten")
    write_files(src.source, {"only.py": "def only():\n    pass\n"})
    git(src.source, "rm", "-rfq", "--cached", ".")
    git(src.source, "add", "-A")
    git(src.source, "commit", "-q", "-m", "rewrite")
    git(src.source, "branch", "-q", "-D", "main")
    git(src.source, "branch", "-q", "-m", "main")
    src.ingest_again()
    git(src.workspace, "reflog", "expire", "--expire=now", "--all")
    git(src.workspace, "gc", "-q", "--prune=now")
    assert GitSourceReader(src.workspace).probe(old) == (True, None)
    blob = GitSourceReader(src.workspace).read_blob(commit_sha=old, path="mod.py", blob_sha=None)
    assert blob.data == PY.encode()


# ---------------------------------------------------------------- failures are explicit, never silent

def test_missing_clone_is_source_unavailable_but_metadata_still_works(db, real, src):
    shutil.rmtree(src.workspace)
    with pytest.raises(SourceUnavailable) as e:
        get(db, real, src, "mod.py")
    assert e.value.details["reason"] == "CLONE_MISSING"
    with pytest.raises(SourceUnavailable):
        sget(db, real, src, "mod.py", "cached")
    with read_transaction(db):                                       # S7: no metadata endpoint depends on Git
        svc = service(db, real.alice, src)
        assert svc.get_repository_summary().data.counts.files_total > 0
        assert svc.get_file("mod.py").data.symbol_count == 4
        assert svc.list_file_symbols("mod.py").data.symbols
        assert svc.get_snapshot_info().data.source.checked is False


def test_integrity_mismatch_is_reported_not_hidden(db, real, src):
    db.execute(update(File).where(File.repo_id == src.repo_id, File.file_path == "mod.py")
               .values(git_blob_sha="1" * 40))
    db.commit()
    d = get(db, real, src, "mod.py").data
    assert d.integrity == "MISMATCH" and d.text == PY and d.blob_sha == git(src.source, "rev-parse", "HEAD:mod.py")


def test_unstored_blob_id_is_unverified(db, real, src):
    db.execute(update(File).where(File.repo_id == src.repo_id, File.file_path == "mod.py").values(git_blob_sha=None))
    db.commit()
    assert get(db, real, src, "mod.py").data.integrity == "UNVERIFIED"


def test_file_removed_from_the_commit_is_reported(db, real, src):
    with read_transaction(db):
        pass
    db.execute(update(File).where(File.repo_id == src.repo_id, File.file_path == "mod.py")
               .values(file_path="ghost.py", git_blob_sha=None))
    db.commit()
    with pytest.raises(SourceUnavailable) as e:
        get(db, real, src, "ghost.py")
    assert e.value.details["reason"] == "PATH_NOT_IN_COMMIT"


# ------------------------------------------------------------------------------------- isolation

def test_other_users_and_pr_snapshots_cannot_reach_source(db, real, src):
    with read_transaction(db):
        svc = service(db, real.alice, src)
        sid = sym(svc, "mod.py", "cached")
    with pytest.raises(NotFound):
        from app.retrieval import authorize_repository, RetrievalService
        authorize_repository(db, real.bob, src.github_repo_id)
    # a symbol that only exists in a PR snapshot of the same repository is not served through MAIN
    main = db.query(File).filter(File.repo_id == src.repo_id).first().snapshot_id
    from database.models.snapshot import Snapshot
    base = db.get(Snapshot, main)
    pr = add_pr_snapshot(db, src.repo, base)
    pr_file = add_file(db, pr, "mod.py")
    pr_sym = add_symbol(db, pr_file, "cached")
    db.commit()
    with pytest.raises(NotFound):
        with read_transaction(db):
            service(db, real.alice, src).get_symbol_source(str(pr_sym.symbol_id))
    with pytest.raises(InvalidArgument):
        with read_transaction(db):
            service(db, real.alice, src).get_symbol_source("not-a-uuid")
    add_file(db, pr, "pr_only.py")
    db.commit()
    with pytest.raises(NotFound):                                    # a file that exists only in a PR snapshot
        get(db, real, src, "pr_only.py")
    # a PR snapshot holding the same path must not change what MAIN serves (or break it)
    d = get(db, real, src, "mod.py").data
    assert d.text == PY and d.commit_sha == src.head()
    assert sid


def test_http_endpoints_and_errors(db, real, src, client):
    r = client.alice.get(url(src, "file/source"), params={"path": "mod.py", "start_line": 8, "end_line": 9})
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["text"] == "    def method(self):\n        return 1\n" and body["integrity"] == "VERIFIED"
    assert body["line_granular"] is True and r.json()["snapshot"]["commit_sha"] == src.head()

    with read_transaction(db):
        svc = service(db, real.alice, src)
        sid = sym(svc, "mod.py", "Outer.method")
    r = client.alice.get(url(src, f"symbols/{sid}/source"), params={"context_lines": 1})
    assert r.status_code == 200 and r.json()["data"]["context_before"] == 1

    assert client.bob.get(url(src, "file/source"), params={"path": "mod.py"}).status_code == 404
    assert client.anon.get(url(src, "file/source"), params={"path": "mod.py"}).status_code in (401, 403)
    assert client.alice.get(url(src, "file/source"), params={"path": "x.py"}).status_code == 404
    assert client.alice.get(url(src, "file/source"), params={"path": "mod.py", "start_line": 99}).status_code == 422
    assert client.alice.get(url(src, "file/source"), params={"path": "mod.py", "start_line": "a"}).status_code == 422
    assert client.alice.get(url(src, f"symbols/{sid}/source"), params={"context_lines": 99}).status_code == 422
    assert client.bob.get(url(src, f"symbols/{sid}/source")).status_code == 404

    shutil.rmtree(src.workspace)
    r = client.alice.get(url(src, "file/source"), params={"path": "mod.py"})
    assert r.status_code == 409 and r.json()["code"] == "SOURCE_UNAVAILABLE" and r.json()["reason"] == "CLONE_MISSING"
    assert str(src.workspace) not in r.text                           # no server paths in errors


def test_snapshot_source_probe_is_opt_in(db, real, src, client):
    r = client.alice.get(url(src, "snapshot")).json()["data"]["source"]
    assert r == {"checked": False, "available": None, "reason": None}
    r = client.alice.get(url(src, "snapshot"), params={"check_source": "true"}).json()["data"]["source"]
    assert r == {"checked": True, "available": True, "reason": None}
    shutil.rmtree(src.workspace)
    r = client.alice.get(url(src, "snapshot"), params={"check_source": "true"}).json()["data"]["source"]
    assert r == {"checked": True, "available": False, "reason": "CLONE_MISSING"}
    assert client.alice.get(url(src, "snapshot")).status_code == 200


def test_query_count_is_constant(db, real, src, engine):
    counts = []
    for path, kw in (("mod.py", {}), ("big.py", {}), ("empty.py", {})):
        with StatementCounter(engine) as c, read_transaction(db):
            service(db, real.alice, src).get_file_source(path, **kw)
        counts.append(c.count)
    assert len(set(counts)) == 1 and counts[0] <= 8, counts
    with read_transaction(db):
        svc = service(db, real.alice, src)
        sid = sym(svc, "mod.py", "Outer")
    with StatementCounter(engine) as c, read_transaction(db):
        service(db, real.alice, src).get_symbol_source(sid, context_lines=5)
    assert c.count <= 8
