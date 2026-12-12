"""
Commit-aware source reading from the repository's Git object store.

Never reads the working directory: it is moved by a hard reset on every refresh, so it does not reflect the
indexed commit. Content is read by blob id (exact, content-addressed). Git failures are reported as
`SourceUnavailable` with a reason and are never papered over with other content: the database transaction
guarantees consistent rows, not the availability of Git (see docs/06, safeguards S2 and S7).
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import limits
from .errors import SourceNotText, SourceTooLarge, SourceUnavailable
from .paths import normalize_file_path

_SHA = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class BlobRead:
    data: bytes
    blob_sha: str                 # the id of the content actually returned
    integrity: str                # VERIFIED | MISMATCH | UNVERIFIED


def git_blob_id(data: bytes) -> str:
    """The id git gives this content (equal to `git hash-object`)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _require_sha(value: Optional[str], what: str) -> str:
    if not isinstance(value, str) or not _SHA.match(value):
        raise SourceUnavailable("INVALID_REFERENCE", f"{what} is not a valid git object id.")
    return value


class GitSourceReader:
    def __init__(self, clone_path: Path, *, env: Optional[dict] = None, timeout: Optional[int] = None):
        """`env` adds variables for git (a partial clone's credentials, see app.services.partial_clone); `timeout` replaces
        the default read timeout (a partial clone may fetch a blob on first read)."""
        self.clone = Path(clone_path)
        self._extra_env = dict(env or {})
        self._timeout = timeout or limits.GIT_READ_TIMEOUT_SECONDS

    # ----------------------------------------------------------------------------- plumbing

    def _git(self, *args: str, timeout: Optional[int] = None) -> subprocess.CompletedProcess:
        env = {**os.environ, **self._extra_env, "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "LC_ALL": "C"}
        try:
            return subprocess.run(["git", "-C", str(self.clone), *args], capture_output=True, timeout=timeout or self._timeout,
                                  check=False, env=env)
        except subprocess.TimeoutExpired:
            raise SourceUnavailable("READ_FAILED", "Reading from git timed out.") from None
        except (FileNotFoundError, NotADirectoryError, PermissionError, OSError):
            raise SourceUnavailable("CLONE_MISSING") from None

    def has_clone(self) -> bool:
        return (self.clone / ".git").exists() or (self.clone / "HEAD").exists()

    def is_shallow(self) -> bool:
        r = self._git("rev-parse", "--is-shallow-repository")
        return r.returncode == 0 and r.stdout.strip() == b"true"

    def _classify_failure(self, stderr: bytes) -> SourceUnavailable:
        text = stderr.decode("utf-8", "replace").lower()
        if "not a git repository" in text or "no such file or directory" in text and "objects" not in text:
            return SourceUnavailable("CLONE_MISSING")
        if "does not exist in" in text or "exists on disk, but not in" in text or "path '" in text:
            return SourceUnavailable("PATH_NOT_IN_COMMIT",
                                     "The file is not present at the indexed commit.")
        if ("not a valid object name" in text or "bad object" in text or "unable to read" in text
                or "could not get object info" in text or "missing" in text):
            if self.is_shallow():
                return SourceUnavailable("SHALLOW_CLONE",
                                         "The clone is shallow and does not contain this historical commit.")
            return SourceUnavailable("OBJECT_MISSING", "The git object is no longer available in the clone.")
        return SourceUnavailable("READ_FAILED")

    def _object_size(self, spec: str) -> int:
        r = self._git("cat-file", "-s", spec)
        if r.returncode != 0:
            raise self._classify_failure(r.stderr)
        try:
            return int(r.stdout.strip())
        except ValueError:
            raise SourceUnavailable("READ_FAILED") from None

    def _read_object(self, spec: str) -> bytes:
        size = self._object_size(spec)
        if size > limits.SOURCE_MAX_BLOB_BYTES:
            raise SourceTooLarge(f"The file is larger than {limits.SOURCE_MAX_BLOB_BYTES} bytes and is not served.")
        r = self._git("cat-file", "blob", spec)
        if r.returncode != 0:
            raise self._classify_failure(r.stderr)
        data = r.stdout
        if b"\0" in data[: limits.BINARY_SNIFF_BYTES]:
            raise SourceNotText("The file is binary.")
        return data

    # ------------------------------------------------------------------------------- public

    def read_blob(self, *, commit_sha: str, path: str, blob_sha: Optional[str]) -> BlobRead:
        """
        Content of `path` as indexed at `commit_sha`.
          1. by the stored blob id (exact);
          2. if that object is gone or was never stored, by `commit:path`, and compared with the stored id:
             VERIFIED (same), MISMATCH (git's content differs from what was indexed, for example an
             end-of-line conversion) or UNVERIFIED (nothing stored to compare with).
        """
        commit = _require_sha(commit_sha, "commit")
        norm = normalize_file_path(path)
        if not self.has_clone():
            raise SourceUnavailable("CLONE_MISSING")

        if blob_sha is not None:
            sha = _require_sha(blob_sha, "blob")
            try:
                data = self._read_object(sha)
            except SourceUnavailable as exc:
                if exc.details.get("reason") not in ("OBJECT_MISSING", "SHALLOW_CLONE", "READ_FAILED"):
                    raise
            else:
                return BlobRead(data=data, blob_sha=git_blob_id(data), integrity="VERIFIED"
                                if git_blob_id(data) == sha else "MISMATCH")

        available, reason = self.probe(commit)             # a missing commit must not look like a missing path
        if not available:
            raise SourceUnavailable(reason or "READ_FAILED")
        data = self._read_object(f"{commit}:{norm}")
        actual = git_blob_id(data)
        integrity = "UNVERIFIED" if blob_sha is None else ("VERIFIED" if actual == blob_sha else "MISMATCH")
        return BlobRead(data=data, blob_sha=actual, integrity=integrity)

    def probe(self, commit_sha: str) -> tuple[bool, Optional[str]]:
        """(available, reason): is the clone present and does it still contain the commit? A point-in-time check."""
        try:
            commit = _require_sha(commit_sha, "commit")
        except SourceUnavailable as exc:
            return False, exc.details["reason"]
        if not self.has_clone():
            return False, "CLONE_MISSING"
        try:
            r = self._git("cat-file", "-e", f"{commit}^{{commit}}")
        except SourceUnavailable as exc:
            return False, exc.details["reason"]
        if r.returncode == 0:
            return True, None
        return False, self._classify_failure(r.stderr).details["reason"]


# Reasons a commit-pinned partial clone can make up for: the local clone, or its copy of these objects, is not here.
FETCHABLE_REASONS = frozenset({"CLONE_MISSING", "OBJECT_MISSING", "SHALLOW_CLONE"})


class FetchingSourceReader:
    """
    The local clone first, exactly as GitSourceReader; when it has no clone or lacks the indexed objects (a repository indexed
    on another machine), the same read from a commit-pinned partial clone (app.services.partial_clone). Content is still
    read by the stored blob id and checked against it, so a fetched byte that differs is reported, never served as verified.
    `store` is a zero-argument callable returning the PartialObjectStore; it is only called when the fallback is needed.
    """

    def __init__(self, primary: GitSourceReader, store):
        self.primary, self._store_factory, self._store = primary, store, None

    def _partial(self):
        if self._store is None:
            self._store = self._store_factory()
        return self._store

    def read_blob(self, *, commit_sha: str, path: str, blob_sha: Optional[str]) -> BlobRead:
        try:
            return self.primary.read_blob(commit_sha=commit_sha, path=path, blob_sha=blob_sha)
        except SourceUnavailable as exc:
            if exc.details.get("reason") not in FETCHABLE_REASONS:
                raise
        reader = self._partial().reader_for(_require_sha(commit_sha, "commit"))
        return reader.read_blob(commit_sha=commit_sha, path=path, blob_sha=blob_sha)

    def probe(self, commit_sha: str) -> tuple[bool, Optional[str]]:
        """Local check only (never fetches): the clone, or else the partial clone, has the commit."""
        ok, reason = self.primary.probe(commit_sha)
        if ok or reason not in FETCHABLE_REASONS:
            return ok, reason
        try:
            return (True, None) if self._partial().has_commit(commit_sha) else (ok, reason)
        except SourceUnavailable:
            return ok, reason
