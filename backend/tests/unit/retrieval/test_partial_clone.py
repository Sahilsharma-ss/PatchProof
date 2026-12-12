"""
Commit-pinned partial clones (app.services.partial_clone) with a local repository acting as the remote: no network.
"""
import subprocess
from pathlib import Path

import pytest

from app.retrieval.errors import SourceUnavailable
from app.retrieval.git_source import FetchingSourceReader, GitSourceReader, git_blob_id
from app.services import partial_clone
from app.services.partial_clone import PartialObjectStore


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def remote(tmp_path, monkeypatch):
    monkeypatch.setenv("PATCHPROOF_SOURCE_FETCH_ALLOW_FILE", "1")
    r = tmp_path / "remote"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    git(r, "config", "uploadpack.allowFilter", "true")
    git(r, "config", "uploadpack.allowAnySHA1InWant", "true")
    (r / "a.py").write_text("def f():\n    return 1\n")
    (r / "big.txt").write_text("x" * 50_000)
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "one")
    first = git(r, "rev-parse", "HEAD")
    (r / "a.py").write_text("def f():\n    return 2\n")
    git(r, "commit", "-qam", "two")
    second = git(r, "rev-parse", "HEAD")
    git(r, "checkout", "-q", "-b", "side", first)       # a commit only on another branch, like a PR head
    (r / "b.py").write_text("y = 3\n")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "side")
    side = git(r, "rev-parse", "HEAD")
    git(r, "checkout", "-q", "main")

    class R:
        pass
    o = R()
    o.path, o.url, o.first, o.second, o.side = r, f"file://{r}", first, second, side
    o.blob = lambda commit, path: git(r, "rev-parse", f"{commit}:{path}")
    return o


def test_reads_the_exact_indexed_commit_by_blob_id(remote, tmp_path):
    store = PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url)
    blob = remote.blob(remote.first, "a.py")
    read = store.reader_for(remote.first).read_blob(commit_sha=remote.first, path="a.py", blob_sha=blob)
    assert (read.data, read.integrity, read.blob_sha) == (b"def f():\n    return 1\n", "VERIFIED", blob)   # not main's newer content
    # blobless: file contents that were never read were not downloaded
    big = remote.blob(remote.first, "big.txt")
    r = subprocess.run(["git", "-C", str(store.path), "cat-file", "-e", big], capture_output=True,
                       env={"GIT_NO_LAZY_FETCH": "1", "PATH": "/usr/bin:/bin:/usr/local/bin"})
    assert r.returncode != 0


def test_a_commit_off_the_default_branch_is_fetched_by_id(remote, tmp_path):
    store = PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url)
    store.reader_for(remote.first)                          # clone exists now, without the side commit
    read = store.reader_for(remote.side).read_blob(commit_sha=remote.side, path="b.py", blob_sha=remote.blob(remote.side, "b.py"))
    assert read.data == b"y = 3\n" and read.integrity == "VERIFIED"


def test_unknown_commit_is_object_missing_and_bad_remote_is_refused(remote, tmp_path, monkeypatch):
    store = PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url)
    with pytest.raises(SourceUnavailable) as e:
        store.reader_for("f" * 40)
    assert e.value.details["reason"] == "OBJECT_MISSING"
    for url in ("ext::sh -c touch% /tmp/pwned", "ssh://git@example.invalid/x.git", "/local/path"):
        with pytest.raises(SourceUnavailable) as e:
            PartialObjectStore(tmp_path / "s2" / "o" / "n", url)
        assert e.value.details["reason"] == "FETCH_FAILED"
    monkeypatch.delenv("PATCHPROOF_SOURCE_FETCH_ALLOW_FILE")
    with pytest.raises(SourceUnavailable):
        PartialObjectStore(tmp_path / "s3" / "o" / "n", remote.url)        # file:// only for tests


def test_fetching_reader_uses_the_clone_first_and_falls_back_only_when_it_cannot(remote, tmp_path):
    calls = []

    def factory():
        calls.append(1)
        return PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url)

    blob = remote.blob(remote.second, "a.py")
    # 1. a local clone that has the objects: the partial store is never created
    local = FetchingSourceReader(GitSourceReader(remote.path), factory)
    assert local.read_blob(commit_sha=remote.second, path="a.py", blob_sha=blob).integrity == "VERIFIED"
    assert calls == []
    # 2. no clone on this machine: the read comes from the partial clone, same bytes, verified
    away = FetchingSourceReader(GitSourceReader(tmp_path / "no-clone"), factory)
    assert away.probe(remote.second) == (False, "CLONE_MISSING")            # probe never fetches
    read = away.read_blob(commit_sha=remote.second, path="a.py", blob_sha=blob)
    assert (read.data, read.integrity) == (b"def f():\n    return 2\n", "VERIFIED")
    assert away.probe(remote.second) == (True, None)                        # now present locally
    # 3. reasons a fetch cannot fix are not retried
    bad = FetchingSourceReader(GitSourceReader(remote.path), factory)
    with pytest.raises(SourceUnavailable) as e:
        bad.read_blob(commit_sha=remote.second, path="nope.py", blob_sha=None)
    assert e.value.details["reason"] == "PATH_NOT_IN_COMMIT" and len(calls) == 1


def test_the_credential_is_minted_once_and_never_written_to_disk(remote, tmp_path):
    minted = []

    def provider():
        minted.append(1)
        return "ghs_SECRETTOKEN123"

    store = PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url, provider)
    reader = store.reader_for(remote.first)
    reader.read_blob(commit_sha=remote.first, path="a.py", blob_sha=remote.blob(remote.first, "a.py"))
    store.reader_for(remote.first)
    assert minted == [1]
    for f in Path(store.path).rglob("*"):
        if f.is_file() and f.stat().st_size < 1_000_000:
            assert b"SECRETTOKEN" not in f.read_bytes(), f
    assert "SECRETTOKEN" not in remote.url


def test_a_failing_token_provider_is_access_denied_without_leaking_its_error(remote, tmp_path):
    def provider():
        raise RuntimeError("401 bad jwt ghs_LEAK")

    store = PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url, provider)
    with pytest.raises(SourceUnavailable) as e:
        store.reader_for(remote.first)
    assert e.value.details["reason"] == "ACCESS_DENIED" and "LEAK" not in str(e.value)


def test_a_stale_installation_is_reported_as_such(remote, tmp_path):
    import httpx
    req = httpx.Request("POST", "https://api.github.com/app/installations/1/access_tokens")

    def provider():
        raise httpx.HTTPStatusError("404 Not Found", request=req, response=httpx.Response(404, request=req))

    store = PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url, provider)
    for _ in range(2):                                   # first failure, then the remembered one: same reason
        with pytest.raises(SourceUnavailable) as e:
            store.reader_for(remote.first)
        assert e.value.details["reason"] == "INSTALLATION_NOT_FOUND" and "reconnect" in str(e.value)


def test_over_the_size_cap_the_store_is_recreated(remote, tmp_path):
    store = PartialObjectStore(tmp_path / "store" / "o" / "n", remote.url, max_bytes=1)
    store.reader_for(remote.first)
    marker = store.path / "marker"
    marker.write_text("old")
    store.reader_for(remote.first)
    assert not marker.exists() and store.has_commit(remote.first)


def test_mode_and_paths():
    assert partial_clone.mode() in ("on-demand", "off")
    with pytest.raises(ValueError):
        partial_clone.store_path("../evil")


def test_a_failed_mint_is_not_retried_on_every_read_and_public_repositories_continue(remote, tmp_path):
    n = []

    def provider():
        n.append(1)
        raise RuntimeError("422")

    private = PartialObjectStore(tmp_path / "p" / "o" / "n", remote.url, provider)
    for _ in range(3):
        with pytest.raises(SourceUnavailable):
            private.reader_for(remote.first)
    assert n == [1]
    public = PartialObjectStore(tmp_path / "q" / "o" / "n", remote.url, provider, public=True)
    read = public.reader_for(remote.first).read_blob(commit_sha=remote.first, path="a.py", blob_sha=remote.blob(remote.first, "a.py"))
    assert read.integrity == "VERIFIED"
