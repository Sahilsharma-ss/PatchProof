"""
PullRequestRetrieval: the pull request layer's entry point, for HTTP routes and for agents.

    access = authorize_repository(db, user_id, github_repo_id)
    with read_transaction(db):
        pr = PullRequestRetrieval(db, access, 42, head_sha=pinned_sha)        # refuses a stale / mismatched layer here
        pr.list_files(); pr.get_file_source(path); pr.changed_symbols(); pr.impact()

Design:
  * It wraps a `RetrievalService` bound to the PR scope, so the MAIN queries are reused, not copied: they read the effective view
    (`in_layer` -> `effective_files`). Only operations whose result is a function of WHICH files and symbols are visible are
    exposed through that delegation (files, tree, outline, symbol search/detail, source). Operations that read stored resolution
    results (callers, callees, dependencies, entity references ...) are deliberately NOT exposed: MAIN's stored results may be
    overridden by this pull request, so the pull request versions below apply the overrides (`effective_relationships`,
    `overridden_references`).
  * The scope is resolved once, in the caller's REPEATABLE READ transaction: the check "READY, built against MAIN's current
    generation, matching the pins" and every read that follows see the same database state.
  * A RAG / hybrid retriever keys its documents on `snapshot` of every response (`pr_number`, `head_sha`, `base_generation`):
    chunks of changed files come from `changed_files()` + `get_file_source()` at that pin, relationships from
    `effective_relationships()`; the same envelope works for MAIN and PR, so no second code path is needed.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from . import limits
from .access import RepoAccess
from .git_source import GitSourceReader
from .pr_schemas import (ChangedFile, ChangedSymbol, EffectiveRelationships, OverlayStatus, OverriddenReference, PrEnvelope, PrImpact,
                         PrListEntry, PrSnapshotRef, PrSummary)
from .queries import pr as q_pr
from .schemas import (DirectoryListing, Envelope, FileDetail, FileEntry, SourceSlice, SymbolBrief, SymbolDetail, SymbolOutline, SymbolSource)
from .scope import SnapshotScope, resolve_pr_scope
from .service import RetrievalService


def list_pull_requests(db: Session, access: RepoAccess, *, limit: int | None = None, offset: int | None = None):
    """Every pull request layer of the repository with its state (stale ones included, flagged not servable)."""
    access.assert_issued()
    limit, offset = limits.validate_page(limit, offset)
    rows, page = q_pr.list_overlays(db, access.repo_id, limit, offset)
    return rows, page


def get_overlay_status(db: Session, access: RepoAccess, pr_number: int) -> OverlayStatus:
    """The state of one layer. Unlike every other call it answers for a stale or building layer (that is its purpose)."""
    access.assert_issued()
    return q_pr.overlay_status(db, access.repo_id, pr_number)


class PullRequestRetrieval:
    def __init__(self, db: Session, access: RepoAccess, pr_number: int, *, head_sha: str | None = None,
                 base_generation: int | None = None, source_reader: GitSourceReader | None = None):
        access.assert_issued()
        self._db = db
        self._access = access
        self._scope: SnapshotScope = resolve_pr_scope(db, access, pr_number, head_sha=head_sha, base_generation=base_generation)
        self._inner = RetrievalService(db, access, self._scope, source_reader=source_reader)

    @property
    def scope(self) -> SnapshotScope:
        return self._scope

    def snapshot_ref(self) -> PrSnapshotRef:
        s = self._scope
        return PrSnapshotRef(status=s.status, pr_number=s.pr_number, head_sha=s.head_sha, base_commit_sha=s.base_commit_sha,
                             base_generation=s.base_generation, built_at=s.ready_at)

    def _wrap(self, data, page=None) -> PrEnvelope:
        return PrEnvelope(snapshot=self.snapshot_ref(), data=data, page=page)

    def _from(self, env: Envelope) -> PrEnvelope:
        return self._wrap(env.data, env.page)

    # ------------------------------------------------------------------ pull request specific

    def get_summary(self) -> PrEnvelope[PrSummary]:
        return self._wrap(q_pr.summary(self._db, self._scope))

    def list_changed_files(self, *, limit: int | None = None, offset: int | None = None) -> PrEnvelope[list[ChangedFile]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_pr.changed_files(self._db, self._scope, limit, offset)
        return self._wrap(rows, page)

    def list_changed_symbols(self, *, path: str | None = None, limit: int | None = None, offset: int | None = None) -> PrEnvelope[list[ChangedSymbol]]:
        limit, offset = limits.validate_page(limit, offset)
        if path is not None:
            from .paths import normalize_file_path
            path = normalize_file_path(path)
        rows, page = q_pr.changed_symbols(self._db, self._scope, path=path, limit=limit, offset=offset)
        return self._wrap(rows, page)

    def list_overridden_references(self, *, limit: int | None = None, offset: int | None = None) -> PrEnvelope[list[OverriddenReference]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_pr.overridden_references(self._db, self._scope, limit, offset)
        return self._wrap(rows, page)

    def get_effective_relationships(self, symbol_id: str) -> PrEnvelope[EffectiveRelationships]:
        return self._wrap(q_pr.effective_relationships(self._db, self._scope, symbol_id))

    def get_impact(self, *, state: str | None = None, channel: str | None = None, limit: int | None = None,
                   offset: int | None = None) -> PrEnvelope[Optional[PrImpact]]:
        limit, offset = limits.validate_page(limit, offset)
        data, page = q_pr.impact(self._db, self._scope, state=state, channel=channel, limit=limit, offset=offset)
        return self._wrap(data, page)

    # ------------------------------------------------------------------ the effective view (shared with MAIN)

    def list_files(self, **kw) -> PrEnvelope[list[FileEntry]]:
        return self._from(self._inner.list_files(**kw))

    def get_directory(self, path: str | None = None, **kw) -> PrEnvelope[DirectoryListing]:
        return self._from(self._inner.get_directory(path, **kw))

    def get_file(self, path: str) -> PrEnvelope[FileDetail]:
        return self._from(self._inner.get_file(path))

    def list_file_symbols(self, path: str, **kw) -> PrEnvelope[SymbolOutline]:
        return self._from(self._inner.list_file_symbols(path, **kw))

    def search_symbols(self, q: str, **kw) -> PrEnvelope[list[SymbolBrief]]:
        return self._from(self._inner.search_symbols(q, **kw))

    def get_symbol(self, symbol_id: str, **kw) -> PrEnvelope[SymbolDetail]:
        return self._from(self._inner.get_symbol(symbol_id, **kw))

    def get_file_source(self, path: str, **kw) -> PrEnvelope[SourceSlice]:
        return self._from(self._inner.get_file_source(path, **kw))

    def get_symbol_source(self, symbol_id: str, **kw) -> PrEnvelope[SymbolSource]:
        return self._from(self._inner.get_symbol_source(symbol_id, **kw))
