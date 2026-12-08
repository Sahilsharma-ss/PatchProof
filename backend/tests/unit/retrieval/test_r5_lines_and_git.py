"""R5 units: line rules, and the Git reader against throw-away repositories (no database)."""
import subprocess
from pathlib import Path

import pytest

from app.retrieval import limits
from app.retrieval.errors import SourceNotText, SourceTooLarge, SourceUnavailable
from app.retrieval.git_source import GitSourceReader, git_blob_id
from app.retrieval.lines import codec_for, is_wide_encoding, split_lines
from app.services import git_workspace


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                                "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                                "HOME": str(cwd)}).stdout.strip()


def commit(repo: Path, files: dict, msg="c") -> str:
    for name, data in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    git(repo, "add", "-A")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "core.autocrlf", "false")
    return r


# ------------------------------------------------------------------------------------------ lines

def test_python_splits_on_crlf_cr_lf_but_not_unicode_separators():
    data = "a\r\nb\rc\nd e".encode()
    assert split_lines(data, "python") == [b"a\r\n", b"b\r", b"c\n", "d e".encode()]


def test_other_languages_split_on_lf_only():
    assert split_lines(b"a\r\nb\rc\nd", "javascript") == [b"a\r\n", b"b\rc\n", b"d"]
    assert split_lines(b"a\r\nb\rc\nd", None) == [b"a\r\n", b"b\rc\n", b"d"]


def test_trailing_terminator_has_no_extra_empty_line_and_empty_has_none():
    assert split_lines(b"a\nb\n", "python") == [b"a\n", b"b\n"]
    assert split_lines(b"a\nb", "python") == [b"a\n", b"b"]
    assert split_lines(b"", "python") == []
    assert split_lines(b"\n", "java") == [b"\n"]
    assert b"".join(split_lines(b"x\r\ny\rz\n", "python")) == b"x\r\ny\rz\n"


def test_codec_labels():
    assert codec_for("utf-8") == "utf-8"
    assert codec_for("utf-8 (lossy)") == "utf-8"
    assert codec_for("latin-1") == "latin-1"
    assert codec_for(None) == "utf-8"
    assert codec_for("no-such-codec") == "utf-8"
    assert is_wide_encoding("utf-16") and is_wide_encoding("utf_32_le") and not is_wide_encoding("utf-8")


# ------------------------------------------------------------------------------------------ reader

def test_reads_by_blob_id_and_verifies(repo):
    c = commit(repo, {"a.py": "x = 1\n"})
    blob = git(repo, "rev-parse", f"{c}:a.py")
    r = GitSourceReader(repo).read_blob(commit_sha=c, path="a.py", blob_sha=blob)
    assert (r.data, r.blob_sha, r.integrity) == (b"x = 1\n", blob, "VERIFIED")
    assert git_blob_id(b"x = 1\n") == blob


def test_reads_the_indexed_commit_not_the_working_tree_or_later_commits(repo):
    c1 = commit(repo, {"a.py": "v1\n"})
    b1 = git(repo, "rev-parse", f"{c1}:a.py")
    c2 = commit(repo, {"a.py": "v2\n"})
    (repo / "a.py").write_text("dirty\n")
    r = GitSourceReader(repo)
    assert r.read_blob(commit_sha=c1, path="a.py", blob_sha=b1).data == b"v1\n"
    assert r.read_blob(commit_sha=c1, path="a.py", blob_sha=None).data == b"v1\n"      # by commit:path
    assert r.read_blob(commit_sha=c2, path="a.py", blob_sha=None).data == b"v2\n"


def test_unverified_when_nothing_was_stored_and_mismatch_when_content_differs(repo):
    c = commit(repo, {"a.py": "x\n"})
    r = GitSourceReader(repo)
    assert r.read_blob(commit_sha=c, path="a.py", blob_sha=None).integrity == "UNVERIFIED"
    # stored id is of bytes git no longer has (e.g. an end-of-line conversion at scan time)
    other = git_blob_id(b"x\r\n")
    got = r.read_blob(commit_sha=c, path="a.py", blob_sha=other)
    assert got.integrity == "MISMATCH" and got.data == b"x\n"


def test_never_falls_back_to_other_content(repo):
    c = commit(repo, {"a.py": "x\n"})
    with pytest.raises(SourceUnavailable) as e:
        GitSourceReader(repo).read_blob(commit_sha=c, path="missing.py", blob_sha=None)
    assert e.value.details["reason"] == "PATH_NOT_IN_COMMIT"


def test_missing_clone(tmp_path):
    with pytest.raises(SourceUnavailable) as e:
        GitSourceReader(tmp_path / "nope").read_blob(commit_sha="a" * 40, path="a.py", blob_sha=None)
    assert e.value.details["reason"] == "CLONE_MISSING"
    assert GitSourceReader(tmp_path / "nope").probe("a" * 40) == (False, "CLONE_MISSING")


def test_missing_object_is_reported(repo):
    commit(repo, {"a.py": "x\n"})
    with pytest.raises(SourceUnavailable) as e:
        GitSourceReader(repo).read_blob(commit_sha="b" * 40, path="a.py", blob_sha="c" * 40)
    assert e.value.details["reason"] == "OBJECT_MISSING"
    assert GitSourceReader(repo).probe("b" * 40) == (False, "OBJECT_MISSING")


def test_probe_true_for_existing_commit(repo):
    c = commit(repo, {"a.py": "x\n"})
    assert GitSourceReader(repo).probe(c) == (True, None)


def test_shallow_clone_missing_history_is_named(tmp_path, repo):
    c1 = commit(repo, {"a.py": "1\n"})
    commit(repo, {"a.py": "2\n"})
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)], check=True,
                   capture_output=True)
    reader = GitSourceReader(shallow)
    assert reader.is_shallow()
    ok, reason = reader.probe(c1)
    assert (ok, reason) == (False, "SHALLOW_CLONE")


def test_invalid_ids_are_refused_without_running_git(repo):
    for bad in ("HEAD", "--upload-pack=x", "zz", "", "A" * 40):
        with pytest.raises(SourceUnavailable) as e:
            GitSourceReader(repo).read_blob(commit_sha=bad, path="a.py", blob_sha=None)
        assert e.value.details["reason"] == "INVALID_REFERENCE"
    c = commit(repo, {"a.py": "x\n"})
    with pytest.raises(SourceUnavailable) as e:
        GitSourceReader(repo).read_blob(commit_sha=c, path="a.py", blob_sha="--bad")
    assert e.value.details["reason"] == "INVALID_REFERENCE"


def test_path_traversal_is_refused(repo):
    c = commit(repo, {"a.py": "x\n"})
    for bad in ("../a.py", "/etc/passwd", "a/../a.py"):
        with pytest.raises(Exception):
            GitSourceReader(repo).read_blob(commit_sha=c, path=bad, blob_sha=None)


def test_binary_is_refused(repo):
    c = commit(repo, {"b.bin": b"abc\x00def"})
    with pytest.raises(SourceNotText):
        GitSourceReader(repo).read_blob(commit_sha=c, path="b.bin", blob_sha=None)


def test_oversize_blob_is_refused_before_reading(repo, monkeypatch):
    c = commit(repo, {"big.txt": "x" * 100})
    monkeypatch.setattr(limits, "SOURCE_MAX_BLOB_BYTES", 50)
    with pytest.raises(SourceTooLarge):
        GitSourceReader(repo).read_blob(commit_sha=c, path="big.txt", blob_sha=None)


def test_pin_keeps_an_unreachable_commit_alive(repo):
    c1 = commit(repo, {"a.py": "old\n"})
    git(repo, "reset", "-q", "--hard", "HEAD")      # c1 is the only commit
    commit(repo, {"a.py": "new\n"})
    git(repo, "reset", "-q", "--hard", c1)           # make c2 unreachable later
    git_workspace.pin_commit(repo, c1)
    assert git(repo, "rev-parse", f"refs/patchproof/indexed/{c1}") == c1
    git_workspace.pin_commit(repo, c1)               # idempotent
    with pytest.raises(git_workspace.GitSyncError):
        git_workspace.pin_commit(repo, "not-a-sha")


def test_pin_survives_gc_after_history_rewrite(repo):
    c1 = commit(repo, {"a.py": "old\n"})
    git_workspace.pin_commit(repo, c1)
    git(repo, "checkout", "-q", "--orphan", "other")
    commit(repo, {"b.py": "new\n"})
    git(repo, "branch", "-q", "-D", "main")
    git(repo, "reflog", "expire", "--expire=now", "--all")
    git(repo, "gc", "-q", "--prune=now")
    assert GitSourceReader(repo).read_blob(commit_sha=c1, path="a.py", blob_sha=None).data == b"old\n"


def test_without_pin_gc_removes_the_commit(repo):
    """Documents why pinning exists."""
    c1 = commit(repo, {"a.py": "old\n"})
    git(repo, "checkout", "-q", "--orphan", "other")
    commit(repo, {"b.py": "new\n"})
    git(repo, "branch", "-q", "-D", "main")
    git(repo, "reflog", "expire", "--expire=now", "--all")
    git(repo, "gc", "-q", "--prune=now")
    assert GitSourceReader(repo).probe(c1)[0] is False
