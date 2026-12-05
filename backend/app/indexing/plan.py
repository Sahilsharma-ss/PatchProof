"""
Change detection (docs/23, section 4): what must be parsed, what disappeared, what can be skipped.

The delta is computed as *the indexable tree on disk* versus *the files recorded in the database* (path and git blob
sha), not from a commit range. That makes it correct after a missed webhook, a force push, a failed earlier job or an
out-of-band edit, and needs no ancestry. Discovery uses the same rules as a full scan (the parser manager's own plan),
so the two cannot disagree about which files are indexable.

Retry policy (design correction 5): a file whose blob sha is unchanged is still re-extracted when
  * it was stored by an older parser version (including PARTIAL and FAILED rows), or
  * it FAILED for a transient reason (extraction timeout, lost worker) and has fewer than MAX_RETRIES attempts.
Deterministic failures (a syntax error the parser cannot recover from) are not retried until the bytes or the parser change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.indexing.canonical import tree_digest
from app.services.parser.isolation import CRASH_PREFIX, TIMEOUT_PREFIX
from app.services.parser.availability import guard_extractors
from app.services.parser.parser_manager import ParserManager
from app.services.parser.versions import is_stale
from app.services.repository_persistence import git_blob_sha
from database.models import File, Snapshot

MAX_RETRIES = 3
_TRANSIENT = (TIMEOUT_PREFIX, CRASH_PREFIX)


@dataclass
class Plan:
    entries: dict[str, str]                    # every indexable file -> git blob sha (what the tree on disk says)
    unsupported: list[str] = field(default_factory=list)
    unavailable: dict[str, str] = field(default_factory=dict)
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    retry: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    unchanged: int = 0
    base_generation: int = 0
    stored_digest: str | None = None
    db_digest: str | None = None

    @property
    def parse_set(self) -> list[str]:
        return sorted({*self.added, *self.modified, *self.retry})

    @property
    def digest(self) -> str:
        return tree_digest(self.entries)

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.modified or self.retry or self.deleted)

    @property
    def baseline_untrusted(self) -> bool:
        """The stored digest exists but no longer matches the database: something changed it outside the engine."""
        return self.stored_digest is not None and self.db_digest != self.stored_digest


def disk_entries(manager: ParserManager, workspace: Path):
    parseable, unsupported, reasons = manager.plan(workspace)
    entries: dict[str, str] = {}
    for path, _language in parseable:
        try:
            entries[manager.relative(path, workspace)] = git_blob_sha(path.read_bytes())
        except OSError:
            continue                             # vanished between discovery and read: treated as absent
    return entries, [manager.relative(Path(p), workspace) if Path(p).is_absolute() else p for p in unsupported], reasons


def db_entries(db: Session, repo_id, snapshot_id) -> dict[str, str]:
    return {p: (b or "") for p, b in db.execute(select(File.file_path, File.git_blob_sha).where(
        File.repo_id == repo_id, File.snapshot_id == snapshot_id))}


def build_plan(db: Session, repo_id, snapshot_id, manager: ParserManager, workspace: Path) -> Plan:
    entries, unsupported, reasons = disk_entries(manager, workspace)
    guard_extractors(reasons, unsupported, db_entries(db, repo_id, snapshot_id))      # before any deletion can be planned
    snap = db.get(Snapshot, snapshot_id)
    plan = Plan(entries=entries, unsupported=unsupported, unavailable=reasons,
                base_generation=snap.index_generation, stored_digest=snap.tree_digest)
    stored = {row[0]: row[1:] for row in db.execute(select(
        File.file_path, File.git_blob_sha, File.parse_status, File.parser_version, File.parse_attempts,
        File.parse_error, File.language).where(File.repo_id == repo_id, File.snapshot_id == snapshot_id))}
    plan.db_digest = tree_digest({p: (v[0] or "") for p, v in stored.items()})
    for path, blob in entries.items():
        cur = stored.get(path)
        if cur is None:
            plan.added.append(path)
            continue
        stored_blob, status, version, attempts, error, language = cur
        if stored_blob is None or stored_blob != blob:
            plan.modified.append(path)
        elif is_stale(version, language):
            plan.retry.append(path)
        elif status == "FAILED" and (error or "").startswith(_TRANSIENT) and attempts < MAX_RETRIES:
            plan.retry.append(path)
        else:
            plan.unchanged += 1
    plan.deleted = sorted(set(stored) - set(entries))
    for lst in (plan.added, plan.modified, plan.retry):
        lst.sort()
    return plan
