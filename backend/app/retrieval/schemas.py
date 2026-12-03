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
    snapshot: SnapshotRef
    data: T
    page: Optional[PageInfo] = None
