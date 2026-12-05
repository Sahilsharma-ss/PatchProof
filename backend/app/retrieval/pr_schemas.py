"""
Response models of the pull request layer. They reuse the retrieval layer's building blocks (`SymbolRef`, `PageInfo`,
`ParseQuality`); only what is specific to a pull request is defined here.

Every response carries a `PrSnapshotRef`: the layer's head commit and the MAIN generation it was built against, so a client (a
UI, an agent, a RAG indexer keyed on `(repo, pr_number, head_sha, base_generation)`) can tell exactly what it read and detect a
change without comparing contents.
"""
from __future__ import annotations

from datetime import datetime
from typing import Generic, Literal, Optional, TypeVar

from .schemas import PageInfo, ParseQuality, SymbolRef, _Model

T = TypeVar("T")


class PrSnapshotRef(_Model):
    kind: Literal["PR"] = "PR"
    status: str
    pr_number: int
    head_sha: Optional[str] = None
    base_commit_sha: Optional[str] = None
    base_generation: Optional[int] = None
    built_at: Optional[datetime] = None


class PrEnvelope(_Model, Generic[T]):
    snapshot: PrSnapshotRef
    data: T
    page: Optional[PageInfo] = None


class SyncJob(_Model):
    kind: str
    status: str                                    # QUEUED | RUNNING | FAILED (the latest one for this pull request)
    attempts: int
    max_attempts: int
    queued_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error: Optional[str] = None


class OverlayStatus(_Model):
    """
    CURRENT   built against MAIN's present generation: served.
    STALE     MAIN moved on (a merge, a push): refused until the rebuild that is queued has run.
    BUILDING  a build is in progress or crashed before publishing: refused.
    FAILED    the last build failed and no layer exists / is READY.
    NOT_BUILT no layer yet, a job is queued or running.
    """
    pr_number: int
    state: Literal["CURRENT", "STALE", "BUILDING", "FAILED", "NOT_BUILT"]
    servable: bool
    reason: Optional[str] = None
    head_sha: Optional[str] = None
    base_commit_sha: Optional[str] = None
    base_generation: Optional[int] = None
    main_commit_sha: Optional[str] = None
    main_generation: Optional[int] = None
    built_at: Optional[datetime] = None
    sync_pending: bool = False                     # a job for this pull request is queued or running (the head may have moved)
    job: Optional[SyncJob] = None


class FileCounts(_Model):
    added: int
    modified: int
    deleted: int
    effective_files: int


class OverrideCounts(_Model):
    resolutions: int                               # MAIN references whose result differs under this pull request
    edges: int                                     # MAIN symbols whose relationship set differs


class ImpactSummary(_Model):
    run_id: str
    status: str
    truncated: bool
    seed_count: int
    node_count: int
    analysis_version: int
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class PrSummary(_Model):
    status: OverlayStatus
    files: FileCounts
    overrides: OverrideCounts
    impact: Optional[ImpactSummary] = None


class PrListEntry(_Model):
    pr_number: int
    state: str
    servable: bool
    head_sha: Optional[str] = None
    base_generation: Optional[int] = None
    built_at: Optional[datetime] = None
    sync_pending: bool = False


class ChangedFile(_Model):
    path: str
    change: Literal["ADDED", "MODIFIED", "DELETED", "RENAMED"]
    old_path: Optional[str] = None
    language: Optional[str] = None
    blob_sha: Optional[str] = None                 # identifies the source bytes at the pull request head (none for a deletion)
    base_blob_sha: Optional[str] = None            # the same file in MAIN (none for an addition)
    line_count: Optional[int] = None
    is_test: bool = False
    parse: ParseQuality


class ChangedSymbol(_Model):
    """A declaration-level change. File-level changes carry no symbol (`change` starts with FILE_)."""
    path: str
    change: str                                    # ADDED | REMOVED | CONTRACT_CHANGED | BODY_CHANGED | FILE_ADDED | FILE_DELETED | FILE_CHANGED | FILE_STATUS
    qualified_name: Optional[str] = None
    symbol_type: Optional[str] = None
    start_line: Optional[int] = None               # in the version `symbol_id` belongs to
    symbol_id: Optional[str] = None                # the id to use against this layer (absent for REMOVED); see base_symbol_id
    base_symbol_id: Optional[str] = None           # the id in MAIN (absent for ADDED)
    body_changed: bool = False
    body_unknown: bool = False                     # a body hash was missing on one side: equality could not be established


class OverriddenReference(_Model):
    """A reference stored in MAIN whose result differs under this pull request."""
    kind: Literal["CALL", "IMPORT", "REFERENCE"]
    ref_id: str
    file_path: Optional[str] = None
    line: Optional[int] = None
    name: Optional[str] = None
    base_resolution: Optional[str] = None
    base_target: Optional[SymbolRef] = None
    resolution: str
    target: Optional[SymbolRef] = None
    method: Optional[str] = None
    reason: Optional[str] = None


class EffectiveCall(_Model):
    call_id: str
    line: Optional[int] = None
    callee_expr: str
    caller: Optional[SymbolRef] = None
    target: Optional[SymbolRef] = None
    resolution: str
    method: Optional[str] = None
    overridden: bool = False                       # the result comes from the pull request, not from MAIN's stored row


class EffectiveEdge(_Model):
    relationship_type: str
    source: SymbolRef
    target: SymbolRef
    resolution: str
    method: Optional[str] = None
    line: Optional[int] = None
    overridden: bool = False


class EffectiveRelationships(_Model):
    """One symbol's relationships as the pull request layer sees them (MAIN's rows with the pull request's overrides applied)."""
    symbol: SymbolRef
    calls_out: list[EffectiveCall]
    callers: list[EffectiveCall]                   # resolved (EXACT / INFERRED) calls whose effective target is this symbol
    edges_out: list[EffectiveEdge]
    edges_in: list[EffectiveEdge]
    truncated: bool = False


class ImpactNodeOut(_Model):
    node_ref: str
    channel: str
    node_kind: str
    state: str
    is_seed: bool
    distance: int
    file_path: Optional[str] = None
    qualified_name: Optional[str] = None
    symbol_type: Optional[str] = None
    start_line: Optional[int] = None
    symbol_id: Optional[str] = None
    reason: Optional[str] = None
    via: Optional[str] = None
    origin_ref: Optional[str] = None
    truncated: bool = False


class PrImpact(_Model):
    run: ImpactSummary
    nodes: list[ImpactNodeOut]
