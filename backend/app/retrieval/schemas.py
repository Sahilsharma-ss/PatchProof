"""
Response models shared by the HTTP routes and by agents (`model_dump()` gives plain JSON).

Common pieces only live here in R0; each later phase adds its own models.
"""
from __future__ import annotations

from datetime import datetime
from typing import Generic, Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")

ParseStatus = Literal["PARSED", "PARTIAL", "FAILED", "UNSUPPORTED", "SKIPPED"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SnapshotRef(_Model):
    """Which snapshot, and which commit, a response was read from."""
    kind: str
    status: str
    commit_sha: Optional[str] = None
    branch_name: Optional[str] = None
    indexed_at: Optional[datetime] = None


class PageInfo(_Model):
    limit: int
    offset: int
    returned: int
    has_more: bool
    total: Optional[int] = None          # only filled when the caller asked for it


class ParseQuality(_Model):
    """
    How trustworthy the data extracted from a file is. PARTIAL means the parser hit a syntax error but
    recovered the rest: the data is usable but may be incomplete. `complete` is true only for PARSED.
    """
    status: ParseStatus
    complete: bool
    message: Optional[str] = None

    @classmethod
    def of(cls, status: str, error: Optional[str]) -> "ParseQuality":
        return cls(status=status, complete=status == "PARSED", message=error or None)


class Envelope(_Model, Generic[T]):
    """`snapshot` is null only for repository-level answers when no snapshot exists yet."""
    snapshot: Optional[SnapshotRef] = None
    data: T
    page: Optional[PageInfo] = None


# ----------------------------------------------------------------------------- R1


class RepositoryInfo(_Model):
    github_repo_id: int
    full_name: str
    name: str
    description: Optional[str] = None
    default_branch: Optional[str] = None
    visibility: Optional[str] = None
    last_fetched_at: Optional[datetime] = None


class Counts(_Model):
    """What the knowledge base holds for the snapshot. Calls and imports are raw extracted references."""
    files_total: int
    files_by_language: dict[str, int]
    files_by_parse_status: dict[str, int]
    symbols_total: int
    symbols_by_type: dict[str, int]
    calls_total: int
    calls_by_resolution: dict[str, int]
    imports_total: int
    imports_by_resolution: dict[str, int]


class SourceProbe(_Model):
    """
    Whether Git can currently provide source for the snapshot. Not checked unless asked: it is a request-time
    probe of the clone, not part of the database transaction, and can change at any moment.
    """
    checked: bool = False
    available: Optional[bool] = None
    reason: Optional[str] = None


class ScanSummary(_Model):
    scan_id: str
    scan_type: str
    status: str
    snapshot_kind: str
    pr_number: Optional[int] = None
    from_commit_sha: Optional[str] = None
    to_commit_sha: Optional[str] = None
    started_at: datetime
    completed_at: Optional[datetime] = None
    duration_seconds: Optional[float] = None
    files_added: int
    files_updated: int
    files_unchanged: int
    files_deleted: int
    files_failed: int
    error_message: Optional[str] = None


class ParseProblem(_Model):
    file_path: str
    language: Optional[str] = None
    parse_status: ParseStatus
    quality: ParseQuality
    line_count: Optional[int] = None


class ScanDetail(_Model):
    scan: ScanSummary
    # Per-scan file results are not stored; these describe the snapshot as it is NOW, not as of this scan.
    problems_scope: Literal["CURRENT_SNAPSHOT"] = "CURRENT_SNAPSHOT"
    current_problem_counts: dict[str, int]
    current_problem_files: list[ParseProblem]
    current_problem_files_truncated: bool


class RepositorySummary(_Model):
    repository: RepositoryInfo
    snapshot_state: str                   # NOT_STARTED | BUILDING | READY | FAILED | DISCARDED
    counts: Optional[Counts] = None       # only for a READY snapshot
    last_scan: Optional[ScanSummary] = None


class SnapshotInfo(_Model):
    snapshot_id: str
    kind: str
    status: str
    commit_sha: Optional[str] = None
    branch_name: Optional[str] = None
    created_at: Optional[datetime] = None
    ready_at: Optional[datetime] = None
    last_scan: Optional[ScanSummary] = None
    source: SourceProbe


# ----------------------------------------------------------------------------- R2


class FileEntry(_Model):
    path: str
    name: str
    extension: Optional[str] = None
    language: Optional[str] = None
    size_bytes: Optional[int] = None
    line_count: Optional[int] = None
    is_test: bool
    module_name: Optional[str] = None
    package_name: Optional[str] = None
    blob_sha: Optional[str] = None           # git id of the indexed content (used to verify source later)
    parse: ParseQuality


class FileDetail(FileEntry):
    exports: list[str] = []
    export_targets: dict[str, str] = {}
    directives: list[str] = []
    encoding: Optional[str] = None
    module_docstring: Optional[str] = None
    has_main: bool = False
    symbol_count: int
    import_count: int
    call_count: int


class DirectoryNode(_Model):
    name: str
    path: str
    file_count: int                          # files below this directory, at any depth


class DirectoryListing(_Model):
    path: str                                # "" is the repository root
    directories: list[DirectoryNode]
    files: list[FileEntry]
