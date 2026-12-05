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
from app.services.parser.versions import is_stale
from app.services.row_mapper import is_recovered, map_contents, map_file_row
from database.models.entity_reference import EntityReference
from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.parameter import Parameter
from database.models.relationship import Relationship
from database.models.symbol import Symbol
from app.indexing.digests import changed_symbol_names, interface_digest, symbol_digests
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
    # Files stored as PARTIAL: the parser hit a syntax error but recovered the rest.
    partial: list[tuple[str, str]] = field(default_factory=list)
    # What the reference resolver needs to plan its work (design doc 08, section 9):
    # (file_id, path) of every file that was added or rewritten (including re-extraction by a newer
    # parser), and (path, module_name) of every file removed from the snapshot.
    changed: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    removed: list[tuple[str, str | None]] = field(default_factory=list)
    # Of `updated`: files rewritten only because their parser_version was older (content unchanged).
    reparsed_for_parser: int = 0
    # Files that changed and could not be extracted this time: their previous facts described other bytes, so they were
    # removed rather than left looking current (the file is stored as FAILED).
    facts_discarded: list[str] = field(default_factory=list)
    # Of `changed`: the files whose DECLARATIONS changed (interface digest differs, new, failed or removed facts). The
    # others changed only inside bodies, so files that depend on them need no re-resolution (app/indexing/digests.py).
    interface_changed: set = field(default_factory=set)
    # Names of symbols added, removed or reshaped by this run (seeds for re-resolving references that never consulted them).
    changed_names: set = field(default_factory=set)
    in_place_files: int = 0


def _bulk(db: Session, model: type, rows: list[dict[str, Any]]) -> None:
    # Core insert on the table, not ORM bulk insert on the model: the ORM
    # version splits rows into separate statements whenever optional columns
    # differ between rows (110 round trips for 376 call rows). Every row from
    # row_mapper has the same keys, so this is a single statement per batch.
    if rows:
        db.execute(insert(model.__table__), rows)


def git_blob_sha(data: bytes) -> str:
    """The id git itself gives this content (equal to `git hash-object`)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _read_file_facts(path: Path) -> tuple[int | None, str | None]:
    try:
        data = path.read_bytes()
    except OSError:
        return None, None
    return len(data), git_blob_sha(data)


# Back to "not resolved yet": the link, its evidence and every resolver field are cleared together,
# so the database invariants (a link exists only with EXACT/INFERRED and evidence) keep holding.
_PENDING_CALL = dict(target_symbol_id=None, resolution="PENDING", resolution_method=None, candidate_count=None,
                     evidence=None, reason_code=None, resolver_version=None, resolved_at=None)
_PENDING_IMPORT = dict(target_symbol_id=None, resolution="PENDING", resolution_method=None, candidate_count=None,
                       evidence=None, reason_code=None, resolver_version=None, resolved_at=None)


_PENDING_REF = dict(target_file_id=None, target_symbol_id=None, resolution="PENDING", resolution_method=None,
                    candidate_count=None, evidence=None, reason_code=None, resolver_version=None, resolved_at=None)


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
    ).values(**_PENDING_CALL))

    # Inbound imports: the imported file's contents are changing.
    db.execute(update(Import).where(
        Import.repo_id == repo_id,
        or_(Import.target_file_id == file_id,
            Import.target_symbol_id.in_(sym_ids)),
    ).values(target_file_id=None, **_PENDING_IMPORT))

    # Inbound entity references (HTML/CSS/SQL/cross-language): the target file or entity is changing.
    db.execute(update(EntityReference).where(
        EntityReference.repo_id == repo_id,
        or_(EntityReference.target_file_id == file_id,
            EntityReference.target_symbol_id.in_(sym_ids)),
    ).values(**_PENDING_REF))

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
    db.execute(delete(EntityReference).where(
        EntityReference.repo_id == repo_id,
        EntityReference.file_id == file_id,
    ))
    # Module-level variables have no symbol, so the cascade does not reach them: delete them by file, otherwise every
    # re-extraction of a changed file would leave another copy of each of them behind.
    db.execute(delete(Variable).where(
        Variable.repo_id == repo_id,
        Variable.file_id == file_id,
    ))
    db.execute(delete(Symbol).where(
        Symbol.repo_id == repo_id,
        Symbol.file_id == file_id,
    ))


def _persist_failure(db: Session, repo_id, root: Path, info: FileInfo, cur: tuple | None, snapshot_id,
                     touched: list | None, discarded: list | None) -> str:
    """
    A file whose extraction failed (syntax the parser cannot recover from, a timeout, a lost worker).

    * A file new to the snapshot is recorded as FAILED with no children, so the knowledge base knows it exists.
    * A known file whose bytes are the ones the stored facts came from keeps them: the failure is about this attempt
      (for example a timeout on a busy machine), not about the facts.
    * A known file whose bytes changed no longer has facts that describe it. They are removed and the file is stored as
      FAILED, with references from other files into it back to PENDING. Presenting them as current would be wrong, and
      the next scan retries the extraction.
    """
    reason = "failed:" + info.parse_error
    if cur is None:
        size, blob_sha = _read_file_facts(root / info.relative_path)
        frow = map_file_row(info, repo_id, uuid.uuid4(), size, snapshot_id=snapshot_id, git_blob_sha=blob_sha)
        frow["parse_attempts"] = 1
        db.execute(insert(File), [frow])
        return reason

    file_id = cur[0]
    stored_blob, stored_status = (cur[4], cur[5]) if len(cur) > 5 else (None, None)
    size, blob_sha = _read_file_facts(root / info.relative_path)
    same_bytes = blob_sha is not None and stored_blob == blob_sha
    if same_bytes and stored_status in ("PARSED", "PARTIAL", "FAILED"):
        # facts (or their absence) still describe these bytes; a retry that failed again is counted (retry policy)
        db.execute(update(File).where(File.repo_id == repo_id, File.file_id == file_id)
                   .values(parse_attempts=File.parse_attempts + 1, parse_error=info.parse_error))
        return reason

    _clear_file_children(db, repo_id, file_id)
    frow = map_file_row(info, repo_id, file_id, size, snapshot_id=snapshot_id, git_blob_sha=blob_sha)
    values = {k: v for k, v in frow.items() if k not in ("file_id", "repo_id", "snapshot_id", "file_path")}
    db.execute(update(File).where(File.repo_id == repo_id, File.file_id == file_id)
               .values(**values, parse_attempts=1, interface_digest=None, updated_at=func.now()))
    if touched is not None:
        touched.append((file_id, info.relative_path))   # the resolver must re-link what pointed into it
    if discarded is not None and stored_status != "FAILED":
        discarded.append(info.relative_path)
    return reason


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
    touched: list | None = None,
    discarded: list | None = None,
    iface: set | None = None,
    names: set | None = None,
    in_place: list | None = None,
) -> str:
    """
    Persist one file. Returns added / updated / unchanged / "failed:<reason>".
    `cur` is (file_id, content_hash[, parser_version]). `touched`, when given, receives (file_id, path) of
    a file that was added or rewritten.
    """

    if info.parse_error and not is_recovered(info):
        return _persist_failure(db, repo_id, root, info, cur, snapshot_id, touched, discarded)

    stored_version = cur[2] if cur is not None and len(cur) > 2 and isinstance(cur[2], int) else None
    if cur is not None and cur[1] == info.content_hash and not is_stale(stored_version, info.language):
        return "unchanged"

    size, blob_sha = _read_file_facts(root / info.relative_path)
    file_id = cur[0] if cur else uuid.uuid4()
    frow = map_file_row(info, repo_id, file_id, size,
                        snapshot_id=snapshot_id, git_blob_sha=blob_sha)
    c = map_contents(
        info,
        repo_id,
        file_id,
        persist_free_names=persist_free_names,
        symbol_id_map=symbol_id_map,
        file_is_test=frow.get("is_test"),
    )
    new_digest = interface_digest(frow, c)
    frow["interface_digest"] = new_digest
    new_syms = symbol_digests(c.symbols)

    if cur is None:
        db.execute(insert(File), [frow])
        status = "added"
        _bulk_children(db, c, with_declarations=True)
        if iface is not None:
            iface.add(file_id)
        if names is not None:
            names |= {n for n, _ in new_syms.values()}
    else:
        old_digest = cur[6] if len(cur) > 6 else None
        stored_status = cur[5] if len(cur) > 5 else None
        values = {k: v for k, v in frow.items()
                  if k not in ("file_id", "repo_id", "snapshot_id", "file_path")}
        # A file re-extracted because its parser is outdated is never treated as body-only: the old extractor's output is not
        # a trustworthy baseline, so its inbound references are re-resolved (conservative, rare, docs/23 correction 6).
        body_only = (new_digest is not None and new_digest == old_digest and stored_status in ("PARSED", "PARTIAL")
                     and not is_stale(stored_version, info.language))
        if body_only:
            # Declarations are identical: keep the symbol rows (and every reference into them), refresh what is not part of
            # the interface, and replace the file's own references.
            _replace_bodies(db, repo_id, file_id, c)
            db.execute(update(File).where(File.repo_id == repo_id, File.file_id == file_id)
                       .values(**values, parse_attempts=0, updated_at=func.now()))
            _bulk_children(db, c, with_declarations=False)
            if in_place is not None:
                in_place.append(info.relative_path)
        else:
            if names is not None:
                names |= changed_symbol_names(_old_digests(db, repo_id, file_id), new_syms)
            _clear_file_children(db, repo_id, file_id)
            db.execute(update(File).where(File.repo_id == repo_id, File.file_id == file_id)
                       .values(**values, parse_attempts=0, updated_at=func.now()))
            _bulk_children(db, c, with_declarations=True)
            if iface is not None:
                iface.add(file_id)
        status = "updated"

    if touched is not None:
        touched.append((file_id, info.relative_path))
    return status


def _old_digests(db: Session, repo_id, file_id) -> dict:
    """Declaration digests of the symbols currently stored for a file (same function as for new rows)."""
    cols = ("symbol_id", "parent_symbol_id", "parser_symbol_id", "symbol_name", "qualified_name", "symbol_type", "signature",
            "return_type", "visibility", "is_public", "is_test", "extra")
    rows = [dict(zip(cols, r)) for r in db.execute(select(*[getattr(Symbol, k) for k in cols]).where(
        Symbol.repo_id == repo_id, Symbol.file_id == file_id))]
    return symbol_digests(rows)


def _bulk_children(db: Session, c, *, with_declarations: bool) -> None:
    if with_declarations:
        _bulk(db, Import, c.imports)
        _bulk(db, Symbol, c.symbols)
        _bulk(db, Parameter, c.parameters)
    else:
        _bulk(db, Import, c.imports)
    _bulk(db, Variable, c.variables)
    _bulk(db, FunctionCall, c.function_calls)
    _bulk(db, UnresolvedReference, c.unresolved_references)
    _bulk(db, EntityReference, c.entity_references)


def _replace_bodies(db: Session, repo_id, file_id, c) -> None:
    """Body-only edit: update the symbol rows in place and delete the file's own non-declaration children."""
    from sqlalchemy import bindparam
    sym_ids = select(Symbol.symbol_id).where(Symbol.repo_id == repo_id, Symbol.file_id == file_id)
    db.execute(delete(FunctionCall).where(FunctionCall.repo_id == repo_id, FunctionCall.source_file_id == file_id))
    db.execute(delete(Import).where(Import.repo_id == repo_id, Import.file_id == file_id))
    db.execute(delete(EntityReference).where(EntityReference.repo_id == repo_id, EntityReference.file_id == file_id))
    db.execute(delete(Variable).where(Variable.repo_id == repo_id, Variable.file_id == file_id))
    db.execute(delete(UnresolvedReference).where(UnresolvedReference.repo_id == repo_id,
                                                 UnresolvedReference.source_symbol_id.in_(sym_ids)))
    if c.symbols:
        t = Symbol.__table__
        db.execute(update(t).where(t.c.repo_id == repo_id, t.c.symbol_id == bindparam("b_id"))
                   .values(start_line=bindparam("b_start"), end_line=bindparam("b_end"),
                           decorated_start_line=bindparam("b_dec"), body_hash=bindparam("b_body"),
                           complexity=bindparam("b_cx"), docstring=bindparam("b_doc"), extra=bindparam("b_extra", type_=t.c.extra.type),
                           updated_at=func.now()),
                   [dict(b_id=r["symbol_id"], b_start=r["start_line"], b_end=r["end_line"],
                         b_dec=r["decorated_start_line"], b_body=r["body_hash"], b_cx=r["complexity"],
                         b_doc=r["docstring"], b_extra=r["extra"]) for r in c.symbols])


def _persist_new_batch(
    db: Session,
    repo_id,
    root: Path,
    infos: list[FileInfo],
    persist_free_names: bool,
    symbol_id_map: dict[str, uuid.UUID],
    snapshot_id,
    names: set | None = None,
) -> list[tuple[uuid.UUID, str]]:
    """
    Insert many brand-new files at once: one INSERT per table instead of
    roughly ten statements per file. Matters when the database is far away
    (every statement is a network round trip). All or nothing: on any error
    the savepoint is rolled back and the caller falls back to file-by-file.
    """
    working = symbol_id_map.copy()
    file_rows: list[dict[str, Any]] = []
    per_table: dict[str, list[dict[str, Any]]] = {
        "imports": [], "symbols": [], "parameters": [], "variables": [],
        "function_calls": [], "unresolved_references": [], "entity_references": [],
    }

    for info in infos:
        size, blob_sha = _read_file_facts(root / info.relative_path)
        file_id = uuid.uuid4()
        frow = map_file_row(info, repo_id, file_id, size,
                            snapshot_id=snapshot_id, git_blob_sha=blob_sha)
        contents = map_contents(info, repo_id, file_id,
                                persist_free_names=persist_free_names,
                                symbol_id_map=working,
                                file_is_test=frow.get("is_test"))
        frow["interface_digest"] = interface_digest(frow, contents)
        if names is not None:
            names |= {n for n, _ in symbol_digests(contents.symbols).values()}
        file_rows.append(frow)
        for name, rows in per_table.items():
            rows.extend(getattr(contents, name))

    with db.begin_nested():
        _bulk(db, File, file_rows)                      # parents before children
        _bulk(db, Import, per_table["imports"])
        _bulk(db, Symbol, per_table["symbols"])         # a class precedes its methods
        _bulk(db, Parameter, per_table["parameters"])
        _bulk(db, Variable, per_table["variables"])
        _bulk(db, FunctionCall, per_table["function_calls"])
        _bulk(db, UnresolvedReference, per_table["unresolved_references"])
        _bulk(db, EntityReference, per_table["entity_references"])   # after symbols: it names them

    symbol_id_map.update(working)
    return [(row["file_id"], row["file_path"]) for row in file_rows]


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

    # 1. Files already stored in this snapshot:
    #    path -> (file_id, content_hash, parser_version, module_name, git_blob_sha, parse_status, interface_digest)
    existing = {
        path: (fid, h, pv, mod, blob, status, idig)
        for path, fid, h, pv, mod, blob, status, idig in db.execute(
            select(File.file_path, File.file_id, File.content_hash, File.parser_version,
                   File.module_name, File.git_blob_sha, File.parse_status, File.interface_digest).where(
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

    # 3a. Brand-new, parseable files go in together (fast path).
    new_files = [i for i in result.files
                 if (not i.parse_error or is_recovered(i)) and i.relative_path not in existing]
    batched: set[str] = set()
    if len(new_files) > 1:
        try:
            batch_names: set = set()
            batch_changed = _persist_new_batch(db, repo_id, root, new_files, persist_free_names,
                                               symbol_id_map, snapshot_id, batch_names)
            stats.changed += batch_changed
            stats.interface_changed |= {fid for fid, _ in batch_changed}
            stats.changed_names |= batch_names
            batched = {i.relative_path for i in new_files}
            stats.added += len(new_files)
            stats.partial += [(i.relative_path, i.parse_error) for i in new_files if i.parse_error]
        except Exception:
            logger.warning("Batch insert failed; falling back to file-by-file",
                           exc_info=True)

    # 3b. Everything else (changed files, unparseable files, batch fallback),
    #     each inside its own savepoint so one bad file cannot spoil the rest.
    seen: set[str] = set(batched)

    for info in result.files:
        path = info.relative_path
        if path in batched:
            continue
        seen.add(path)

        # A copy, so a failed file cannot contaminate the shared mapping.
        working_map = symbol_id_map.copy()
        touched: list[tuple[uuid.UUID, str]] = []
        discarded: list[str] = []
        iface: set = set()
        names: set = set()
        in_place: list[str] = []

        try:
            with db.begin_nested():
                status = _persist_one(
                    db, repo_id, root, info, existing.get(path),
                    persist_free_names, working_map,
                    snapshot_id=snapshot_id, touched=touched, discarded=discarded,
                    iface=iface, names=names, in_place=in_place,
                )
        except Exception as exc:
            logger.exception("Persisting %s failed", path)
            stats.failed.append((path, f"{type(exc).__name__}: {exc}"))
            continue

        if status.startswith("failed:"):
            stats.failed.append((path, status[7:]))
            stats.changed += touched                  # its dependants must be re-resolved when its facts were removed
            stats.interface_changed |= {fid for fid, _ in touched}
            stats.facts_discarded += discarded
        else:
            symbol_id_map.update(working_map)
            setattr(stats, status, getattr(stats, status) + 1)
            stats.changed += touched
            stats.interface_changed |= iface
            stats.changed_names |= names
            stats.in_place_files += len(in_place)
            cur = existing.get(path)
            if status == "updated" and cur is not None and cur[1] == info.content_hash:
                stats.reparsed_for_parser += 1
            if info.parse_error and status in ("added", "updated"):
                stats.partial.append((path, info.parse_error))

    # 4. Files that disappeared from the repository are removed (hard delete)
    if detect_deletions:
        # A file that exists but could not be extracted (its extractor is unavailable) is NOT a deleted file: keep it.
        protected = {p for p in getattr(result, "unsupported", ()) or ()}
        for path, (file_id, _hash, _pv, module_name, _blob, _status, _idig) in existing.items():
            if path in seen or path in protected:
                continue
            try:
                with db.begin_nested():
                    _clear_file_children(db, repo_id, file_id)
                    db.execute(delete(File).where(
                        File.repo_id == repo_id, File.file_id == file_id))
                stats.deleted += 1
                stats.removed.append((path, module_name))
            except Exception as exc:
                stats.failed.append((path, f"delete: {type(exc).__name__}: {exc}"))

    return stats


def delete_paths(db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID, paths: list[str],
                 names: set | None = None) -> list[tuple[str, str | None]]:
    """
    Remove the given files (a delta's deletions) with the same cleanup as a full scan: inbound references return to
    PENDING, derived edges and the file's own facts go. Returns (path, module_name) of what was removed. Flush-only.
    """
    removed: list[tuple[str, str | None]] = []
    if not paths:
        return removed
    rows = db.execute(select(File.file_path, File.file_id, File.module_name).where(
        File.repo_id == repo_id, File.snapshot_id == snapshot_id, File.file_path.in_(paths))).all()
    for path, file_id, module_name in rows:
        if names is not None:
            names |= set(db.scalars(select(Symbol.symbol_name).where(Symbol.repo_id == repo_id, Symbol.file_id == file_id)))
        _clear_file_children(db, repo_id, file_id)
        db.execute(delete(File).where(File.repo_id == repo_id, File.file_id == file_id))
        removed.append((path, module_name))
    return removed
