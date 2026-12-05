"""
Per-file extraction budgets, enforced by killing a worker process.

Why: extraction time is not bounded by file size. A syntax-invalid file whose error recovery yields a flat tree made the
JavaScript extractor quadratic (a 64 KB file took 12.6 s; a 5 MB one would take hours), and a repository scan runs the
extractors serially, so one such file stalled the whole scan. A timeout on a thread cannot help: Python cannot stop a
running computation, so it would keep burning CPU after the "timeout". Here every file is extracted by a separate
operating-system process, and the parent kills that process when the file's time budget is spent. A killed or crashed
worker costs only the file it was working on: the file is reported as failed and a fresh worker takes the next one.

    ExtractionBudget(timeout_seconds=30, workers=1, max_worker_losses=25)
    with IsolatedExtractor(budget, repo_root) as iso:
        infos = iso.extract_many([(path, language), ...])

Properties:
  * Every file gets a FileInfo, in the order given. A file that exhausted its budget has
    parse_error = "ExtractionTimeout: ...", one whose worker died has "ExtractionWorkerCrashed: ...".
  * After `max_worker_losses` such files the run is abandoned with ExtractionBudgetExceeded instead of spending
    hours on a repository full of hostile files; the scan above then fails as a whole and the snapshot keeps its
    previous state.
  * Workers run with a minimal environment (no database URL, no GitHub credentials) and the parent only unpickles a
    fixed list of parser model classes from them, so a compromised parser cannot reach secrets or run code here.
  * Nothing is left behind: workers are terminated and reaped when the extractor closes, and a worker whose parent
    disappears exits by itself when its input pipe closes.

Configuration (environment; see resolve_budget): PARSER_ISOLATION=off disables it; PARSER_FILE_TIMEOUT_SECONDS,
PARSER_WORKERS, PARSER_MAX_WORKER_LOSSES. The budget covers reading the file and extracting it, not the one-off
start-up of a worker.
"""
from __future__ import annotations

import dataclasses
import io
import json
import logging
import os
import pickle
import selectors
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from app.services.parser.models import parser_models
from app.services.parser.models.parser_models import FileInfo

logger = logging.getLogger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parents[3]          # the directory that contains the `app` package
MAX_FRAME_BYTES = 64 * 1024 * 1024                         # the largest FileInfo seen in practice is about 0.6 MB
START_TIMEOUT_SECONDS = 30.0                               # a worker must answer its first ping within this
_HEADER = struct.Struct(">I")
_ENV_PASSED = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")   # nothing else reaches a worker

TIMEOUT_PREFIX = "ExtractionTimeout"
CRASH_PREFIX = "ExtractionWorkerCrashed"


class ExtractionBudgetExceeded(RuntimeError):
    """Too many files exhausted their budget or lost their worker; the run was abandoned."""


class _Timeout(Exception):
    pass


class WorkerCrashed(Exception):
    pass


# ----------------------------------------------------------------------------------------------- configuration

@dataclass(frozen=True)
class ExtractionBudget:
    timeout_seconds: float = 30.0       # per file; roughly 100x the slowest file of the largest repositories tried
    workers: int = 1                    # parallel worker processes; results keep the order of the input regardless
    max_worker_losses: int = 25         # files whose worker had to be killed or was lost, before the run is abandoned

    def __post_init__(self) -> None:
        if not (0 < self.timeout_seconds <= 3600):
            raise ValueError("PARSER_FILE_TIMEOUT_SECONDS must be between 0 and 3600")
        if not (1 <= self.workers <= 32):
            raise ValueError("PARSER_WORKERS must be between 1 and 32")
        if self.max_worker_losses < 1:
            raise ValueError("PARSER_MAX_WORKER_LOSSES must be at least 1")


def resolve_budget(environ: Optional[Mapping[str, str]] = None) -> Optional[ExtractionBudget]:
    """The budget from the environment, or None when isolation is switched off (PARSER_ISOLATION=off)."""
    env = os.environ if environ is None else environ
    if env.get("PARSER_ISOLATION", "on").strip().lower() in ("0", "off", "false", "no"):
        return None

    def number(name: str, default, cast):
        raw = env.get(name)
        if raw is None or not raw.strip():
            return default
        try:
            return cast(raw)
        except ValueError:
            raise ValueError(f"{name} must be a number, got {raw!r}") from None

    return ExtractionBudget(
        timeout_seconds=number("PARSER_FILE_TIMEOUT_SECONDS", 30.0, float),
        workers=number("PARSER_WORKERS", 1, int),
        max_worker_losses=number("PARSER_MAX_WORKER_LOSSES", 25, int),
    )


@dataclass
class ExtractionStats:
    files: int = 0
    timeouts: int = 0
    crashes: int = 0
    workers_started: int = 0
    seconds: float = 0.0


# ----------------------------------------------------------------------------------------------- wire format

_MODEL_CLASSES = frozenset(n for n, o in vars(parser_models).items() if dataclasses.is_dataclass(o))
_BUILTINS = frozenset({"set", "frozenset", "list", "dict", "tuple", "str", "int", "float", "bool", "bytes"})


class _ReplyUnpickler(pickle.Unpickler):
    """Only the parser's own plain data classes and builtin containers may be rebuilt from a worker's reply."""

    def find_class(self, module: str, name: str):
        if module == "builtins" and name in _BUILTINS:
            return super().find_class(module, name)
        if module == parser_models.__name__ and name in _MODEL_CLASSES:
            return getattr(parser_models, name)
        raise pickle.UnpicklingError(f"forbidden global in worker reply: {module}.{name}")


def loads_reply(payload: bytes) -> FileInfo:
    reply = _ReplyUnpickler(io.BytesIO(payload)).load()
    if not (isinstance(reply, tuple) and len(reply) == 2 and reply[0] == "ok" and isinstance(reply[1], FileInfo)):
        raise pickle.UnpicklingError("unexpected worker reply")
    return reply[1]


def _relative(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base).as_posix()
    except (ValueError, OSError):
        return path.as_posix()


def failure_info(path: Path, language: str, base: Path, message: str) -> FileInfo:
    return FileInfo(file_path=str(path), language=language, relative_path=_relative(path, base), parse_error=message)


# ----------------------------------------------------------------------------------------------- one worker process

class _Worker:
    def __init__(self) -> None:
        env = {k: os.environ[k] for k in _ENV_PASSED if k in os.environ}
        env["PYTHONPATH"] = str(BACKEND_ROOT)
        env["PYTHONIOENCODING"] = "utf-8"
        self._stderr = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "app.services.parser.worker"], cwd=str(BACKEND_ROOT), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr, bufsize=0, close_fds=True,
            start_new_session=(os.name == "posix"))
        self._fd = self.proc.stdout.fileno()
        self._selector = selectors.DefaultSelector()
        self._selector.register(self._fd, selectors.EVENT_READ)
        try:
            self.call({"op": "ping"}, START_TIMEOUT_SECONDS)
        except BaseException:
            self.kill()
            raise

    def alive(self) -> bool:
        return self.proc.poll() is None

    def call(self, message: dict, timeout: float) -> bytes:
        data = json.dumps(message).encode("utf-8")
        deadline = time.monotonic() + timeout
        try:
            self.proc.stdin.write(_HEADER.pack(len(data)) + data)
        except OSError as exc:
            raise WorkerCrashed(f"could not send the request: {exc}") from exc
        (size,) = _HEADER.unpack(self._read_exact(_HEADER.size, deadline))
        if size > MAX_FRAME_BYTES:
            raise WorkerCrashed(f"reply of {size} bytes exceeds the {MAX_FRAME_BYTES} byte limit")
        return self._read_exact(size, deadline)

    def _read_exact(self, n: int, deadline: float) -> bytes:
        chunks: list[bytes] = []
        while n > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._selector.select(remaining):
                raise _Timeout()
            chunk = os.read(self._fd, min(n, 1 << 20))
            if not chunk:
                raise WorkerCrashed(f"worker exited with code {self.proc.poll()}")
            chunks.append(chunk)
            n -= len(chunk)
        return b"".join(chunks)

    def stderr_tail(self, limit: int = 600) -> str:
        try:
            self._stderr.seek(0, os.SEEK_END)
            size = self._stderr.tell()
            self._stderr.seek(max(0, size - limit))
            return self._stderr.read().decode("utf-8", "replace").strip()
        except (OSError, ValueError):
            return ""

    def kill(self) -> None:
        """Stop the process for certain, reap it and release its pipes."""
        if self.proc.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(self.proc.pid, signal.SIGKILL)      # the worker is its own process group leader
                else:
                    self.proc.kill()
            except (ProcessLookupError, PermissionError):
                self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:                          # a SIGKILLed process that does not die: report loudly
            logger.error("extraction worker %s did not exit after SIGKILL", self.proc.pid)
        self._release()

    def close(self) -> None:
        """Polite shutdown (end of input), then kill if it does not follow."""
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.kill()

    def _release(self) -> None:
        for closer in (self.proc.stdin.close, self.proc.stdout.close, self._selector.close, self._stderr.close):
            try:
                closer()
            except (OSError, ValueError):
                pass


# ----------------------------------------------------------------------------------------------- the supervisor

class IsolatedExtractor:
    """Extract files in worker processes under an ExtractionBudget. Use as a context manager."""

    def __init__(self, budget: ExtractionBudget, repo_root: str | Path,
                 extractor_options: Optional[Mapping[str, Any]] = None) -> None:
        self.budget = budget
        self.base = Path(repo_root).resolve()
        self.options = dict(extractor_options or {})
        json.dumps(self.options)                                   # TypeError now, not in the middle of a scan
        self.stats = ExtractionStats()
        self._lock = threading.Lock()
        self._local = threading.local()
        self._workers: list[_Worker] = []
        self._losses = 0
        self._abort = threading.Event()

    def __enter__(self) -> "IsolatedExtractor":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            workers, self._workers = self._workers, []
        for worker in workers:
            worker.close()

    # -- worker lifecycle (one worker per extraction thread)

    def _worker(self) -> _Worker:
        worker = getattr(self._local, "worker", None)
        if worker is not None and not worker.alive():
            self._discard(worker)                                  # it died while idle: replace it, not the file's fault
            worker = None
        if worker is None:
            worker = _Worker()
            with self._lock:
                self._workers.append(worker)
                self.stats.workers_started += 1
            self._local.worker = worker
        return worker

    def _discard(self, worker: _Worker) -> None:
        worker.kill()
        with self._lock:
            if worker in self._workers:
                self._workers.remove(worker)
        if getattr(self._local, "worker", None) is worker:
            self._local.worker = None

    def _lose_a_worker(self, timed_out: bool) -> None:
        with self._lock:
            self._losses += 1
            self.stats.timeouts += timed_out
            self.stats.crashes += not timed_out
            if self._losses >= self.budget.max_worker_losses:
                self._abort.set()

    # -- extraction

    def _extract_one(self, path: Path, language: str) -> Optional[FileInfo]:
        if self._abort.is_set():
            return None
        request = {"op": "extract", "path": str(path), "language": language,
                   "repo_root": str(self.base), "options": self.options}
        try:
            worker = self._worker()
        except (_Timeout, WorkerCrashed, OSError) as exc:
            self._lose_a_worker(timed_out=False)
            return failure_info(path, language, self.base,
                                f"{CRASH_PREFIX}: a worker could not be started ({type(exc).__name__}: {exc})")
        try:
            payload = worker.call(request, self.budget.timeout_seconds)
            try:
                return loads_reply(payload)
            except Exception as exc:                                # any malformed or forbidden reply
                raise WorkerCrashed(f"invalid reply from the worker ({type(exc).__name__}: {exc})") from exc
        except _Timeout:
            self._discard(worker)
            self._lose_a_worker(timed_out=True)
            try:
                size = f", file of {path.stat().st_size} bytes"
            except OSError:
                size = ""
            return failure_info(path, language, self.base,
                                f"{TIMEOUT_PREFIX}: exceeded the {self.budget.timeout_seconds:g} s extraction budget{size}; "
                                "the worker was terminated")
        except WorkerCrashed as exc:
            tail = worker.stderr_tail()
            self._discard(worker)
            self._lose_a_worker(timed_out=False)
            detail = f"{exc}" + (f" | worker stderr: {tail}" if tail else "")
            return failure_info(path, language, self.base, f"{CRASH_PREFIX}: {detail}"[:1000])

    def extract_many(self, items: Sequence[tuple[Path, str]]) -> list[FileInfo]:
        """A FileInfo per (path, language) item, in the same order."""
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.budget.workers, thread_name_prefix="extract") as pool:
            futures = [pool.submit(self._extract_one, path, language) for path, language in items]
            results = [f.result() for f in futures]
        self.stats.files += len(items)
        self.stats.seconds += time.monotonic() - started
        if self._abort.is_set():
            raise ExtractionBudgetExceeded(
                f"{self._losses} file(s) exhausted the extraction budget or lost their worker "
                f"(limit {self.budget.max_worker_losses}); the run was abandoned")
        return [r for r in results if r is not None]
