"""
Local git workspace: one shared clone per repository, kept up to date.

    <WORKSPACE_ROOT>/<owner>/<name>

The clone belongs to the repository, not to a user, so two users of the same
repository share it. Analysis only ever reads it, so updating means
"make it equal to the remote" (fetch + hard reset), never a merge.
"""
from __future__ import annotations

import base64
import contextlib
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

try:                      # POSIX only; on other platforms updates are simply not serialized
    import fcntl
except ImportError:       # pragma: no cover
    fcntl = None

CLONE_TIMEOUT = 600
GIT_TIMEOUT = 120
# How long one sync waits for another sync of the same repository to finish.
LOCK_TIMEOUT = CLONE_TIMEOUT + 3 * GIT_TIMEOUT

_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class GitSyncError(RuntimeError):
    """Cloning or updating the workspace failed. The message is safe to store."""


def workspace_root() -> Path:
    root = Path(os.getenv("WORKSPACE_ROOT", "./workspaces"))
    if not root.is_absolute():
        root = Path(__file__).resolve().parents[2] / root
    return root


def repo_path(full_name: str, root: Path | None = None) -> Path:
    """
    Where a repository's clone lives. `full_name` comes from GitHub, but it is
    still validated: no "..", no absolute paths, exactly "owner/name".
    """
    parts = full_name.split("/")
    if len(parts) != 2 or not all(_SEGMENT.match(p) and p not in (".", "..") and ".." not in p
                                  for p in parts):
        raise ValueError(f"unsafe repository name: {full_name!r}")
    base = (root or workspace_root()).resolve()
    path = (base / parts[0] / parts[1]).resolve()
    if base not in path.parents:
        raise ValueError(f"repository path escapes the workspace: {full_name!r}")
    return path


def _env(token: str | None) -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"          # never wait for a password
    env.pop("GIT_ASKPASS", None)
    if token:
        # The token goes in a header, not in the URL or on the command line,
        # so it does not show up in `ps`, in .git/config or in error text.
        cred = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraheader"
        env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {cred}"
    return env


# Options for every step that writes a working tree (clone, reset, worktree add):
#   core.symlinks=false  a symlink in the repository becomes a small text file instead of a link, so it cannot point the
#                        parser at files elsewhere on this server;
#   core.autocrlf=false  the files are the committed bytes on every OS. With a global autocrlf=true (the Windows default)
#                        git writes CRLF, the indexer then hashes and parses bytes Git does not have, and every later read
#                        is (correctly) reported as an integrity MISMATCH. A repository's own .gitattributes still apply.
CHECKOUT_OPTS = ("-c", "core.symlinks=false", "-c", "core.autocrlf=false")


def _git(args: list[str], *, token: str | None, timeout: int, cwd: Path | None = None) -> str:
    cmd = ["git"]
    if cwd is not None:
        cmd += ["-C", str(cwd)]
    # The subcommand for messages, skipping leading `-c key=value` options.
    verb = next((a for a in args if not a.startswith("-") and "=" not in a), args[0])
    try:
        r = subprocess.run(cmd + args, env=_env(token), capture_output=True, text=True,
                           timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise GitSyncError(f"git {verb} timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise GitSyncError("git is not installed on the server") from exc
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip()[-1000:]
        if token:
            msg = msg.replace(token, "***")
        raise GitSyncError(f"git {verb} failed: {msg}")
    return r.stdout.strip()


def head(dest: Path) -> tuple[str, str | None]:
    sha = _git(["rev-parse", "HEAD"], token=None, timeout=30, cwd=dest)
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], token=None, timeout=30, cwd=dest)
    return sha, (None if branch == "HEAD" else branch)


@contextlib.contextmanager
def _repo_lock(dest: Path):
    """
    One sync of a repository at a time, across threads AND processes (a file lock next to
    the clone). Without it two simultaneous updates run `git reset` in the same working
    tree and fail on git's own index.lock.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:                                   # pragma: no cover
        yield
        return
    with open(dest.parent / f".{dest.name}.lock", "w") as handle:
        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise GitSyncError("another update of this repository is taking too long")
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def sync_repository(clone_url: str, dest: Path, *, token: str | None = None,
                    branch: str | None = None) -> tuple[str, str | None]:
    """
    Make `dest` an up-to-date clone of `clone_url`; returns (commit sha, branch).
    Serialized per repository (see _repo_lock). Clones into a temporary directory and
    renames it into place, so a half-written clone is never visible.
    """
    with _repo_lock(dest):
        return _sync_locked(clone_url, dest, token=token, branch=branch)


def _sync_locked(clone_url: str, dest: Path, *, token: str | None,
                 branch: str | None) -> tuple[str, str | None]:
    dest.parent.mkdir(parents=True, exist_ok=True)

    if not (dest / ".git").exists():
        if dest.exists():
            raise GitSyncError(f"{dest} exists but is not a git clone")
        tmp = dest.parent / f".{dest.name}.tmp-{uuid.uuid4().hex[:8]}"
        try:
            # CHECKOUT_OPTS: no symlinks, and the committed bytes (see above).
            _git([*CHECKOUT_OPTS, "clone", "--quiet", "--no-tags", "--",
                  clone_url, str(tmp)], token=token, timeout=CLONE_TIMEOUT)
            try:
                os.rename(tmp, dest)
            except OSError:
                # Someone else finished first; use theirs.
                if not (dest / ".git").exists():
                    raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if (dest / ".git").exists() and not branch:
            return head(dest)

    # The database is the source of truth for where the repository lives
    # (it can be renamed or moved); keep the clone's remote in step with it.
    _git(["remote", "set-url", "origin", clone_url], token=None, timeout=30, cwd=dest)
    _git(["fetch", "--quiet", "--prune", "--no-tags", "origin", branch or "HEAD"],
         token=token, timeout=GIT_TIMEOUT, cwd=dest)
    # Every checkout step needs CHECKOUT_OPTS, not only the first one
    # (a `-c` before `clone` is not saved in the clone's config).
    _git([*CHECKOUT_OPTS, "reset", "--quiet", "--hard", "FETCH_HEAD"],
         token=None, timeout=GIT_TIMEOUT, cwd=dest)
    _git(["clean", "--quiet", "-ffdx"], token=None, timeout=GIT_TIMEOUT, cwd=dest)
    return head(dest)


@contextlib.contextmanager
def checkout_pull_request(dest: Path, number: int, *, token: str | None = None):
    """
    Check the head of pull request `number` out into a temporary worktree of the clone at `dest` and yield (path, head sha).
    The head comes from `refs/pull/<n>/head` of the BASE repository, so a fork needs no credentials of its own. The main
    working tree is never touched (MAIN indexing keeps running against it); the worktree is removed afterwards.
    """
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise GitSyncError("invalid pull request number")
    work = dest.parent / f".{dest.name}.pr-{number}-{uuid.uuid4().hex[:8]}"
    with _repo_lock(dest):
        _git(["fetch", "--quiet", "--no-tags", "origin", f"+refs/pull/{number}/head:refs/patchproof/pr/{number}"],
             token=token, timeout=GIT_TIMEOUT, cwd=dest)
        sha = _git(["rev-parse", f"refs/patchproof/pr/{number}"], token=None, timeout=30, cwd=dest)
        _git([*CHECKOUT_OPTS, "worktree", "add", "--quiet", "--detach", str(work), sha],
             token=None, timeout=GIT_TIMEOUT, cwd=dest)
    try:
        yield work, sha
    finally:
        with _repo_lock(dest):
            try:
                _git(["worktree", "remove", "--force", str(work)], token=None, timeout=60, cwd=dest)
            except GitSyncError:
                shutil.rmtree(work, ignore_errors=True)
                _git(["worktree", "prune"], token=None, timeout=60, cwd=dest)


PIN_NAMESPACE = "refs/patchproof/indexed"


def pin_commit(dest: Path, commit_sha: str) -> None:
    """
    Keep an indexed commit reachable with a ref of its own. Without it, a force-push upstream plus
    `fetch --prune` and automatic gc can delete the commit's objects, and the source of an old snapshot
    could no longer be read. Pins are never removed while a snapshot may reference the commit.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", commit_sha or ""):
        raise GitSyncError("cannot pin an invalid commit id")
    _git(["update-ref", f"{PIN_NAMESPACE}/{commit_sha}", commit_sha], token=None, timeout=30, cwd=dest)
