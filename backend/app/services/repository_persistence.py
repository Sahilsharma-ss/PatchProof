"""
Writes parser output (FileInfo objects) into the Repository Knowledge Base.

Flush-only: the caller owns the transaction (commit or rollback).
Everything is scoped by (repo_id, snapshot_id); the parser knows nothing about
the database and this module knows nothing about how files were parsed.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.orm import Session

from app.services.parser.models.parser_models import FileInfo
from app.services.parser.parser_manager import ParseResult
from app.services.row_mapper import map_contents, map_file_row
from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.parameter import Parameter
from database.models.relationship import Relationship
from database.models.symbol import Symbol
from database.models.unresolved_reference import UnresolvedReference
from database.models.variable import Variable

logger = logging.getLogger(__name__)


@dataclass
class PersistStats:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)


def _bulk(db: Session, model: type, rows: list[dict[str, Any]]) -> None:
    if rows:
        db.execute(insert(model), rows)


def git_blob_sha(data: bytes) -> str:
    """The id git itself gives this content (equal to `git hash-object`)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _read_file_facts(path: Path) -> tuple[int | None, str | None]:
    try:
        data = path.read_bytes()
    except OSError:
        return None, None
    return len(data), git_blob_sha(data)


def _clear_file_children(db: Session, repo_id, file_id) -> None:
    """
    Remove everything derived from one file's old contents, and mark the rows
    in OTHER files that pointed into it as PENDING so the resolver re-links
    them. (The foreign keys would null the targets anyway; doing it here also
    resets the resolution status, which a foreign key cannot do.)
    """
    sym_ids = select(Symbol.symbol_id).where(
        Symbol.repo_id == repo_id,
        Symbol.file_id == file_id,
    )

    # Inbound calls: target is about to disappear.
    db.execute(update(FunctionCall).where(
        FunctionCall.repo_id == repo_id,
        FunctionCall.target_symbol_id.in_(sym_ids),
    ).values(target_symbol_id=None, resolution="PENDING",
             resolution_method=None, candidate_count=None))

    # Inbound imports: the imported file's contents are changing.
    db.execute(update(Import).where(
        Import.repo_id == repo_id,
        or_(Import.target_file_id == file_id,
            Import.target_symbol_id.in_(sym_ids)),
    ).values(target_file_id=None, target_symbol_id=None, resolution="PENDING",
             resolution_method=None))

    # Derived edges touching this file. (Symbol-level edges would also be
    # removed by ON DELETE CASCADE; file-level edges need this.)
    db.execute(delete(Relationship).where(
        Relationship.repo_id == repo_id,
        or_(
            Relationship.source_file_id == file_id,
            Relationship.target_file_id == file_id,
            Relationship.source_symbol_id.in_(sym_ids),
            Relationship.target_symbol_id.in_(sym_ids),
        ),
    ))

    # This file's own facts. Deleting symbols cascades to their parameters,
    # variables, calls and unresolved references.
    db.execute(delete(FunctionCall).where(
        FunctionCall.repo_id == repo_id,
        FunctionCall.source_file_id == file_id,
    ))
    db.execute(delete(Import).where(
        Import.repo_id == repo_id,
        Import.file_id == file_id,
    ))
    db.execute(delete(Symbol).where(
        Symbol.repo_id == repo_id,
        Symbol.file_id == file_id,
    ))


def _persist_one(
    db: Session,
    repo_id,
    root: Path,
    info: FileInfo,
    cur: tuple | None,
    persist_free_names: bool,
    symbol_id_map: dict[str, uuid.UUID],
    *,
    snapshot_id=None,
) -> str:
    """Persist one file. Returns added / updated / unchanged / "failed:<reason>"."""

    # A file that failed parsing never modifies existing records. A brand-new
    # file is still recorded (parse_status = FAILED, no children) so that the
    # knowledge base knows it exists.
    if info.parse_error:
        if cur is None:
            frow = map_file_row(info, repo_id, uuid.uuid4(), None, snapshot_id=snapshot_id)
            db.execute(insert(File), [frow])
        return "failed:" + info.parse_error

    if cur is not None and cur[1] == info.content_hash:
        return "unchanged"

    size, blob_sha = _read_file_facts(root / info.relative_path)
    file_id = cur[0] if cur else uuid.uuid4()
    frow = map_file_row(info, repo_id, file_id, size,
                        snapshot_id=snapshot_id, git_blob_sha=blob_sha)

    if cur is None:
        db.execute(insert(File), [frow])
        status = "added"
    else:
        _clear_file_children(db, repo_id, file_id)
        values = {k: v for k, v in frow.items()
                  if k not in ("file_id", "repo_id", "snapshot_id", "file_path")}
        db.execute(
            update(File)
            .where(File.repo_id == repo_id, File.file_id == file_id)
            .values(**values, updated_at=func.now())
        )
        status = "updated"

    c = map_contents(
        info,
        repo_id,
        file_id,
        persist_free_names=persist_free_names,
        symbol_id_map=symbol_id_map,
        file_is_test=frow.get("is_test"),
    )

    _bulk(db, Import, c.imports)
    _bulk(db, Symbol, c.symbols)
    _bulk(db, Parameter, c.parameters)
    _bulk(db, Variable, c.variables)
    _bulk(db, FunctionCall, c.function_calls)
    _bulk(db, UnresolvedReference, c.unresolved_references)

    return status


def persist_parse_result(
    db: Session,
    repo_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    result: ParseResult,
    workspace_root: str | Path,
    *,
    persist_free_names: bool = True,
    detect_deletions: bool = True,
) -> PersistStats:
    """
    Flush-only persistence into one snapshot.

    Existing parser symbol ids are mapped to their database UUIDs so a symbol
    keeps its identity across rescans. The caller commits or rolls back.
    """

    root = Path(workspace_root).resolve()
    stats = PersistStats()

    # 1. Files already stored in this snapshot: path -> (file_id, content_hash)
    existing = {
        path: (fid, h)
        for path, fid, h in db.execute(
            select(File.file_path, File.file_id, File.content_hash).where(
                File.repo_id == repo_id,
                File.snapshot_id == snapshot_id,
            )
        )
    }

    # 2. parser symbol id -> database UUID, for this snapshot only
    symbol_id_map: dict[str, uuid.UUID] = {
        parser_id: db_id
        for parser_id, db_id in db.execute(
            select(Symbol.parser_symbol_id, Symbol.symbol_id)
            .join(File, (File.repo_id == Symbol.repo_id) & (File.file_id == Symbol.file_id))
            .where(
                File.repo_id == repo_id,
                File.snapshot_id == snapshot_id,
                Symbol.parser_symbol_id.is_not(None),
            )
        )
    }

    # 3. Persist parsed files, each inside its own savepoint
    seen: set[str] = set()

    for info in result.files:
        path = info.relative_path
        seen.add(path)

        # A copy, so a failed file cannot contaminate the shared mapping.
        working_map = symbol_id_map.copy()

        try:
            with db.begin_nested():
                status = _persist_one(
                    db, repo_id, root, info, existing.get(path),
                    persist_free_names, working_map,
                    snapshot_id=snapshot_id,
                )
        except Exception as exc:
            logger.exception("Persisting %s failed", path)
            stats.failed.append((path, f"{type(exc).__name__}: {exc}"))
            continue

        if status.startswith("failed:"):
            stats.failed.append((path, status[7:]))
        else:
            symbol_id_map.update(working_map)
            setattr(stats, status, getattr(stats, status) + 1)

    # 4. Files that disappeared from the repository are removed (hard delete)
    if detect_deletions:
        for path, (file_id, _hash) in existing.items():
            if path in seen:
                continue
            try:
                with db.begin_nested():
                    _clear_file_children(db, repo_id, file_id)
                    db.execute(delete(File).where(
                        File.repo_id == repo_id, File.file_id == file_id))
                stats.deleted += 1
            except Exception as exc:
                stats.failed.append((path, f"delete: {type(exc).__name__}: {exc}"))

    return stats
