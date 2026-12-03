"""Resolve the references of one snapshot and store the results (R2: Python imports)."""
from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import update
from sqlalchemy.orm import Session

from database.models import Scan

from .loader import load_layer
from .registry import resolver_class
from .sink import WriteStats, write_import_results


@dataclass
class ResolutionStats:
    language: str
    resolver_version: int
    files: int = 0
    files_incomplete: int = 0                    # PARTIAL or FAILED: negative results about them are not trusted
    imports: Counter = field(default_factory=Counter)          # status -> count
    import_reasons: Counter = field(default_factory=Counter)   # reason_code -> count
    imports_write: WriteStats = field(default_factory=WriteStats)

    def as_json(self) -> dict:
        return {"language": self.language, "resolver_version": self.resolver_version, "files": self.files,
                "files_incomplete": self.files_incomplete, "imports": dict(self.imports),
                "import_reasons": dict(self.import_reasons),
                "rows_written": {"imports": self.imports_write.changed}}


def resolve_snapshot(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, *, language: str = "python",
                     scan_id: uuid.UUID | None = None) -> ResolutionStats:
    """
    Resolve every import of `language` in the snapshot against the snapshot's own files and store the results.
    Idempotent: unchanged facts produce unchanged rows. Flush-only; the caller commits. Whole-snapshot for now;
    the dirty-set planner (design doc 08, section 9) arrives with R6.
    """
    cls = resolver_class(language)
    if cls is None:
        raise ValueError(f"no reference resolver for {language!r}")
    view = load_layer(db, repo_id, snapshot_id, language)
    resolver = cls(view)
    results = resolver.resolve_imports()

    stats = ResolutionStats(language, cls.version, files=len(view.files),
                            files_incomplete=sum(1 for f in view.files.values() if not f.complete))
    for r in results.values():
        stats.imports[r.status] += 1
        if r.reason:
            stats.import_reasons[r.reason] += 1
    stats.imports_write = write_import_results(db, repo_id, view.imports.keys(), results, version=cls.version)
    if scan_id is not None:
        db.execute(update(Scan).where(Scan.scan_id == scan_id, Scan.repo_id == repo_id)
                   .values(resolution_stats=stats.as_json()))
    return stats
