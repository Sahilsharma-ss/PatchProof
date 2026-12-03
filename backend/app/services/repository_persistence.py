
from __future__ import annotations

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


def _fit(model: type, row: dict[str, Any]) -> dict[str, Any]:
    """Drop extra until the JSONB column exists on that model."""
    if hasattr(model, "extra"):
        return row
    return {k: v for k, v in row.items() if k != "extra"}


def _bulk(db: Session, model: type, rows: list[dict[str, Any]]) -> None:
    if rows:
        db.execute(insert(model), [_fit(model, r) for r in rows])


def _clear_file_children(db: Session, repo_id, file_id) -> None:
    sym_ids = select(Symbol.symbol_id).where(
        Symbol.repo_id == repo_id,
        Symbol.file_id == file_id,
    )

    db.execute(delete(Relationship).where(
        Relationship.repo_id == repo_id,
        or_(
            Relationship.source_file_id == file_id,
            Relationship.target_file_id == file_id,
            Relationship.source_symbol_id.in_(sym_ids),
            Relationship.target_symbol_id.in_(sym_ids),
        ),
    ))

    db.execute(update(FunctionCall).where(
        FunctionCall.repo_id == repo_id,
        FunctionCall.target_symbol_id.in_(sym_ids),
    ).values(target_symbol_id=None))

    db.execute(delete(FunctionCall).where(
        FunctionCall.repo_id == repo_id,
        FunctionCall.source_file_id == file_id,
    ))

    db.execute(delete(UnresolvedReference).where(
        UnresolvedReference.repo_id == repo_id,
        UnresolvedReference.source_symbol_id.in_(sym_ids),
    ))

    db.execute(delete(Parameter).where(
        Parameter.repo_id == repo_id,
        Parameter.symbol_id.in_(sym_ids),
    ))

    db.execute(delete(Variable).where(
        Variable.repo_id == repo_id,
        Variable.file_id == file_id,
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
) -> str:

    # Never modify database records for a file that failed parsing.
    if info.parse_error:
        return "failed:" + info.parse_error

    try:
        size = (root / info.relative_path).stat().st_size
    except OSError:
        size = None

    file_id = cur[0] if cur else uuid.uuid4()

    frow = _fit(
        File,
        map_file_row(info, repo_id, file_id, size),
    )

    if cur is None:
        db.execute(insert(File), [frow])
        status = "added"

    else:
        _, old_hash, was_deleted = cur

        if old_hash == info.content_hash and not was_deleted:
            return "unchanged"

        _clear_file_children(db, repo_id, file_id)

        values = {
            k: v
            for k, v in frow.items()
            if k not in ("file_id", "repo_id", "file_path")
        }

        db.execute(
            update(File)
            .where(
                File.repo_id == repo_id,
                File.file_id == file_id,
            )
            .values(
                **values,
                is_deleted=False,
                updated_at=func.now(),
            )
        )

        status = "updated"

    c = map_contents(
        info,
        repo_id,
        file_id,
        persist_free_names=persist_free_names,
        symbol_id_map=symbol_id_map,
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
    result: ParseResult,
    workspace_root: str | Path,
    *,
    persist_free_names: bool = True,
    detect_deletions: bool = True,
) -> PersistStats:
    """
    Flush-only persistence.

    Existing parser symbol IDs are mapped to their database UUIDs.
    The caller is responsible for committing or rolling back.
    """

    root = Path(workspace_root).resolve()
    stats = PersistStats()

    # ---------------------------------------------------------
    # 1. Load existing repository files
    # ---------------------------------------------------------

    existing = {
        path: (fid, h, bool(deleted))
        for path, fid, h, deleted in db.execute(
            select(
                File.file_path,
                File.file_id,
                File.content_hash,
                File.is_deleted,
            ).where(File.repo_id == repo_id)
        )
    }

    # ---------------------------------------------------------
    # 2. Build repository-wide parser ID -> database UUID map
    # ---------------------------------------------------------

    symbol_id_map: dict[str, uuid.UUID] = {
        parser_id: db_id
        for parser_id, db_id in db.execute(
            select(
                Symbol.parser_symbol_id,
                Symbol.symbol_id,
            ).where(
                Symbol.repo_id == repo_id,
                Symbol.parser_symbol_id.is_not(None),
            )
        )
    }

    # ---------------------------------------------------------
    # 3. Persist parsed files
    # ---------------------------------------------------------

    seen: set[str] = set()

    for info in result.files:
        path = info.relative_path
        seen.add(path)

        # Use a temporary copy so failed file transactions
        # cannot contaminate the repository-wide mapping.
        working_symbol_id_map = symbol_id_map.copy()

        try:
            with db.begin_nested():
                status = _persist_one(
                    db,
                    repo_id,
                    root,
                    info,
                    existing.get(path),
                    persist_free_names,
                    working_symbol_id_map,
                )

        except Exception as exc:
            logger.exception("Persisting %s failed", path)

            stats.failed.append(
                (path, f"{type(exc).__name__}: {exc}")
            )
            continue

        # Only publish mappings from successfully persisted files.
        if not status.startswith("failed:"):
            symbol_id_map.update(working_symbol_id_map)

        if status.startswith("failed:"):
            stats.failed.append((path, status[7:]))

        else:
            setattr(
                stats,
                status,
                getattr(stats, status) + 1,
            )

    # ---------------------------------------------------------
    # 4. Detect and remove deleted repository files
    # ---------------------------------------------------------

    if detect_deletions:
        for path, (file_id, _h, was_deleted) in existing.items():

            if path in seen or was_deleted:
                continue

            try:
                with db.begin_nested():
                    _clear_file_children(db, repo_id, file_id)

                    db.execute(
                        update(File)
                        .where(
                            File.repo_id == repo_id,
                            File.file_id == file_id,
                        )
                        .values(
                            is_deleted=True,
                            updated_at=func.now(),
                        )
                    )

                stats.deleted += 1

            except Exception as exc:
                stats.failed.append(
                    (path, f"delete: {type(exc).__name__}: {exc}")
                )

    return stats
