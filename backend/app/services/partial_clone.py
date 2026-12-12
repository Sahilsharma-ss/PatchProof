"""
Commit-pinned partial clones: source for repositories whose full clone is not on this machine (docs/31, section A).

    <WORKSPACE_ROOT>/.partial-objects/<owner>/<name>      a bare, blobless clone (commits and trees only)

When retrieval needs a file and the local clone is missing (indexed on another machine) or lacks the objects, the reader
asks this store for the exact indexed commit:

  1. clone `--bare --filter=blob:none` once (small: no file contents);
  2. if the commit is not there, fetch exactly that commit by id (GitHub serves any reachable commit, PR heads included);
  3. read the file by its stored blob id: git fetches just that blob from the promisor remote; the caller checks the bytes
     against the stored id (git_source.read_blob), so a differing byte is never served as verified.

Security: the credential is a GitHub App installation token scoped to this one repository, minted when a fetch is needed,
passed to git as an HTTP header in the environment (never in a URL, argument, config file or log) and never stored. Only https
remotes are used (file:// only when PATCHPROOF_SOURCE_FETCH_ALLOW_FILE=1, for tests); git's ext:: and other transports are
disabled. Nothing is written to the database. Bounded disk: a store larger than PATCHPROOF_SOURCE_FETCH_MAX_MB is dropped and
re-created on the next need (everything in it can be fetched again by id).

Mode: PATCHPROOF_SOURCE_FETCH = on-demand (default) | off.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from app.retrieval.errors import SourceUnavailable
from app.retrieval.git_source import GitSourceReader, _require_sha
from app.services import git_workspace
from app.services.git_workspace import GitSyncError, _env, _git, _repo_lock

logger = logging.getLogger(__name__)

STORE_DIR = ".partial-objects"
CLONE_TIMEOUT = 120
FETCH_TIMEOUT = 60
READ_TIMEOUT = 60                 # a first read may fetch the blob over the network
DEFAULT_MAX_MB = 512
TOKEN_TTL = 45 * 60               # installation tokens live 60 minutes; re-mint well before
FAILURE_TTL = 60                  # after a failed mint, fail fast instead of retrying on every read
_SAFE = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]


def mode() -> str:
    return (os.getenv("PATCHPROOF_SOURCE_FETCH") or "on-demand").strip().lower()


def _allow_file() -> bool:
    return os.getenv("PATCHPROOF_SOURCE_FETCH_ALLOW_FILE") == "1"


def _max_bytes() -> int:
    try:
        return max(1, int(os.getenv("PATCHPROOF_SOURCE_FETCH_MAX_MB") or DEFAULT_MAX_MB)) * 1024 * 1024
    except ValueError:
        return DEFAULT_MAX_MB * 1024 * 1024


def store_path(full_name: str) -> Path:
    return git_workspace.repo_path(full_name, root=git_workspace.workspace_root() / STORE_DIR)


def _dir_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _reason(exc: GitSyncError) -> str:
    text = str(exc).lower()
    if any(s in text for s in ("authentication failed", "could not read username", "403", "repository not found",
                               "permission denied", "access denied")):
        return "ACCESS_DENIED"
    if any(s in text for s in ("not our ref", "couldn't find remote ref", "no such remote ref", "unadvertised object",
                               "did not send all necessary objects", "bad object", "not a valid object")):
        return "OBJECT_MISSING"
    return "FETCH_FAILED"


class PartialObjectStore:
    def __init__(self, path: Path, clone_url: str, token_provider: Callable[[], Optional[str]] = lambda: None, *,
                 max_bytes: Optional[int] = None, public: bool = False):
        self.path, self.clone_url, self._token_provider = Path(path), clone_url, token_provider
        self.max_bytes = max_bytes or _max_bytes()
        self.public = public
        self._token: Optional[str] = None
        self._token_at: Optional[float] = None
        self._failed_at: Optional[float] = None
        self._failure = "ACCESS_DENIED"
        self._lock = threading.Lock()
        self._check_url()

    def _check_url(self) -> None:
        url = self.clone_url or ""
        if url.startswith("https://"):
            return
        if url.startswith("file://") and _allow_file():
            return
        raise SourceUnavailable("FETCH_FAILED", "The repository's remote is not an https URL; source cannot be fetched.")

    def _git_opts(self) -> list[str]:
        opts = list(_SAFE)
        if self.clone_url.startswith("file://"):
            opts += ["-c", "protocol.file.allow=always"]
        return opts

    def _credential(self) -> Optional[str]:
        """The installation token, minted on first need and reused until TOKEN_TTL. A failed mint is remembered for
        FAILURE_TTL; a public repository then proceeds without a credential."""
        with self._lock:
            now = time.monotonic()
            if self._token_at is not None and now - self._token_at < TOKEN_TTL:
                return self._token
            if self._failed_at is not None and now - self._failed_at < FAILURE_TTL:
                if self.public:
                    return None
                raise SourceUnavailable(self._failure, _FAILURE_TEXT[self._failure])
            try:
                self._token, self._token_at, self._failed_at = self._token_provider(), now, None
            except Exception as exc:                 # noqa: BLE001 - reported as a reason, never as the token or its error text
                self._failed_at, self._failure = now, _mint_failure(exc)
                logger.warning("partial clone %s: could not mint an installation token (%s, %s)", self.path.name,
                               type(exc).__name__, self._failure)
                if self.public:
                    return None
                raise SourceUnavailable(self._failure, _FAILURE_TEXT[self._failure]) from None
            return self._token

    # ---------------------------------------------------------------- local (no network)

    def exists(self) -> bool:
        return (self.path / "HEAD").exists()

    def has_commit(self, commit_sha: str) -> bool:
        if not self.exists():
            return False
        env = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
        r = subprocess.run(["git", "-C", str(self.path), "cat-file", "-e", f"{_require_sha(commit_sha, 'commit')}^{{commit}}"],
                           capture_output=True, timeout=30, check=False, env=env)
        return r.returncode == 0

    # ---------------------------------------------------------------- network

    def _clone(self, token: Optional[str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.parent / f".{self.path.name}.tmp-{uuid.uuid4().hex[:8]}"
        try:
            _git([*self._git_opts(), "clone", "--quiet", "--bare", "--filter=blob:none", "--no-tags", "--",
                  self.clone_url, str(tmp)], token=token, timeout=CLONE_TIMEOUT)
            os.rename(tmp, self.path)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def reader_for(self, commit_sha: str) -> GitSourceReader:
        """A reader over this store that contains `commit_sha` (fetched if needed). Raises SourceUnavailable with a reason."""
        sha = _require_sha(commit_sha, "commit")
        with _repo_lock(self.path):
            if self.exists() and _dir_bytes(self.path) > self.max_bytes:
                logger.info("partial clone %s is over its size cap; recreating it", self.path.name)
                shutil.rmtree(self.path, ignore_errors=True)
            if not self.has_commit(sha):
                token = self._credential()
                try:
                    if not self.exists():
                        self._clone(token)
                    if not self.has_commit(sha):
                        _git([*self._git_opts(), "fetch", "--quiet", "--filter=blob:none", "--no-tags", "origin", sha],
                             token=token, timeout=FETCH_TIMEOUT, cwd=self.path)
                except GitSyncError as exc:
                    raise SourceUnavailable(_reason(exc), "The indexed commit could not be fetched from the remote.") from None
                if not self.has_commit(sha):
                    raise SourceUnavailable("OBJECT_MISSING", "The indexed commit is no longer available from the remote.")
        token = self._credential()                   # the lazy blob fetch inside `git cat-file` needs it too
        env = _env(token)
        extra = {k: v for k, v in env.items() if k.startswith("GIT_CONFIG_")}
        # The lazy blob fetch runs inside `git cat-file`: give it the credential header and the protocol restrictions.
        n = int(extra.get("GIT_CONFIG_COUNT", "0"))
        for opt in self._git_opts()[1::2]:
            k, v = opt.split("=", 1)
            extra[f"GIT_CONFIG_KEY_{n}"], extra[f"GIT_CONFIG_VALUE_{n}"] = k, v
            n += 1
        extra["GIT_CONFIG_COUNT"] = str(n)
        return GitSourceReader(self.path, env=extra, timeout=READ_TIMEOUT)


# ---------------------------------------------------------------------------------------------------- wiring

_FAILURE_TEXT = {
    "ACCESS_DENIED": "A GitHub credential for this repository could not be obtained.",
    "INSTALLATION_NOT_FOUND": "The GitHub App installation stored for this repository no longer exists; a user with access "
                              "must reconnect the repository so its current installation is recorded.",
}


def _mint_failure(exc: BaseException) -> str:
    """Stable reason for a failed mint. GitHub answers 404 for an installation id that is not (or no longer) this app's."""
    resp = getattr(exc, "response", None)
    return "INSTALLATION_NOT_FOUND" if getattr(resp, "status_code", None) == 404 else "ACCESS_DENIED"


def _mint(installation_id: int, github_repo_id: int) -> str:
    from app.services.github_app import create_installation_token

    def run():
        return asyncio.run(create_installation_token(installation_id, [github_repo_id]))["token"]
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return run()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:     # called from inside an event loop
        return pool.submit(run).result(timeout=40)


_STORES: dict = {}
_STORES_LOCK = threading.Lock()


def store_for(db, access) -> PartialObjectStore:
    """The partial clone store of an authorized repository, one per repository per process (so its token is reused).
    Reads the remote, installation and visibility from the repository row."""
    from sqlalchemy import select
    from database.models.repository import Repository
    row = db.execute(select(Repository.clone_url, Repository.installation_id, Repository.github_repo_id, Repository.visibility)
                     .where(Repository.repo_id == access.repo_id)).one_or_none()
    if row is None:
        raise SourceUnavailable("FETCH_FAILED", "The repository record is missing.")
    clone_url, installation_id, github_repo_id, visibility = row
    path = store_path(access.full_name)
    key = (access.repo_id, clone_url, installation_id, str(path))
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            provider = (lambda: _mint(installation_id, github_repo_id)) if installation_id else (lambda: None)
            store = PartialObjectStore(path, clone_url, provider, public=(visibility or "").lower() == "public")
            _STORES[key] = store
    return store
