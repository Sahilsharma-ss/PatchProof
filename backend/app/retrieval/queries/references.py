"""Raw (unresolved) references: calls and imports as extracted, and name-only call-site search."""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy import Integer, and_, cast, select
from sqlalchemy.orm import Session

from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.symbol import Symbol

from .. import limits
from ..errors import InvalidArgument, NotFound
from ..pagination import make_page
from ..paths import normalize_dir_path, normalize_file_path
from ..schemas import (RESOLVED_STATES, CallFlags, CallSiteSearch, PageInfo, ParseQuality, RawCall, RawImport)
from ..scope import SnapshotScope
from .files import _in_directory
from .symbols import parse_symbol_id

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _column_order():
    return cast(FunctionCall.extra["column"].astext, Integer).asc().nulls_last()


def _cap_args(args) -> list[str]:
    if not isinstance(args, list):
        return []
    out = [str(a)[: limits.CALL_ARGUMENT_MAX_CHARS] for a in args[: limits.CALL_ARGUMENT_MAX_COUNT]]
    return out


def _is_resolved(resolution: str, target) -> bool:
    return resolution in RESOLVED_STATES and target is not None


def _call_query(scope: SnapshotScope):
    """Calls of the scope's files with the facts of their file and source symbol; the only way call queries start."""
    return (
        select(FunctionCall, File.file_path, File.parse_status, File.parse_error, Symbol.qualified_name)
        .join(File, and_(File.repo_id == FunctionCall.repo_id, File.file_id == FunctionCall.source_file_id))
        .outerjoin(Symbol, and_(Symbol.repo_id == FunctionCall.repo_id,
                                Symbol.symbol_id == FunctionCall.source_symbol_id))
        .where(FunctionCall.repo_id == scope.repo_id, File.repo_id == scope.repo_id,
               File.snapshot_id == scope.snapshot_id)
    )


def _raw_call(row) -> RawCall:
    c, path, pstatus, perror, source_symbol = row
    x = c.extra if isinstance(c.extra, dict) else {}
    resolved = _is_resolved(c.resolution, c.target_symbol_id)
    column = x.get("column")
    return RawCall(
        call_id=str(c.call_id), called_name=c.called_name, receiver=c.receiver,
        callee_expr=x.get("callee_expr") if isinstance(x.get("callee_expr"), str) else None,
        call_kind=c.call_kind, line=c.line_number,
        column_byte=column if isinstance(column, int) and not isinstance(column, bool) else None,
        arguments=_cap_args(c.arguments), arg_count=x.get("arg_count") if isinstance(x.get("arg_count"), int) else None,
        keyword_names=[str(k) for k in x["keyword_names"]] if isinstance(x.get("keyword_names"), list) else [],
        flags=CallFlags(**{k: bool(x.get(k)) for k in CallFlags.model_fields}),
        source_symbol_id=str(c.source_symbol_id) if c.source_symbol_id else None, source_symbol=source_symbol,
        file_path=path, resolution=c.resolution, resolved=resolved, resolution_method=c.resolution_method,
        target_symbol_id=str(c.target_symbol_id) if resolved else None,    # a stale target is never shown as resolved
        candidate_count=c.candidate_count, parse=ParseQuality.of(pstatus, perror),
    )


def _ordered_page(db: Session, query, limit: int, offset: int):
    rows = db.execute(
        query.order_by(File.file_path, FunctionCall.line_number.asc().nulls_last(), _column_order(),
                       FunctionCall.call_id).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    return [_raw_call(r) for r in rows], page


def _file_of(db: Session, scope: SnapshotScope, path: str) -> File:
    norm = normalize_file_path(path)
    f = db.scalar(select(File).where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id,
                                     File.file_path == norm))
    if f is None:
        raise NotFound("File not found.")
    return f


def symbol_calls(db: Session, scope: SnapshotScope, symbol_id, limit: int, offset: int) -> tuple[list[RawCall], PageInfo]:
    sid = parse_symbol_id(symbol_id)
    exists = db.scalar(
        select(Symbol.symbol_id).join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
        .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id == sid, File.repo_id == scope.repo_id,
               File.snapshot_id == scope.snapshot_id))
    if exists is None:
        raise NotFound("Symbol not found.")
    return _ordered_page(db, _call_query(scope).where(FunctionCall.source_symbol_id == sid), limit, offset)


def file_calls(db: Session, scope: SnapshotScope, path: str, limit: int, offset: int) -> tuple[list[RawCall], PageInfo]:
    f = _file_of(db, scope, path)
    return _ordered_page(db, _call_query(scope).where(FunctionCall.source_file_id == f.file_id), limit, offset)


def file_imports(db: Session, scope: SnapshotScope, path: str, limit: int, offset: int) -> tuple[list[RawImport], PageInfo]:
    f = _file_of(db, scope, path)
    rows = db.scalars(
        select(Import).where(Import.repo_id == scope.repo_id, Import.file_id == f.file_id)
        .order_by(Import.line_number.asc().nulls_last(), Import.module_name, Import.imported_name.asc().nulls_first(),
                  Import.import_id).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    quality = ParseQuality.of(f.parse_status, f.parse_error)
    out = []
    for i in rows:
        x = i.extra if isinstance(i.extra, dict) else {}
        level = x.get("level") if isinstance(x.get("level"), int) and not isinstance(x.get("level"), bool) else 0
        resolved = i.resolution in RESOLVED_STATES and (i.target_file_id is not None or i.target_symbol_id is not None)
        out.append(RawImport(
            import_id=str(i.import_id), module=i.module_name, imported_name=i.imported_name, alias=i.alias,
            line=i.line_number, is_star=i.imported_name == "*", is_relative=level > 0 or i.module_name.startswith("."),
            relative_level=level, is_static=bool(x.get("is_static")), is_conditional=bool(x.get("is_conditional")),
            is_type_checking=bool(x.get("is_type_checking")),
            scope=x.get("scope") if isinstance(x.get("scope"), str) else None,
            resolved_module=x.get("resolved_module") if isinstance(x.get("resolved_module"), str) else None,
            candidate_modules=[str(m) for m in x["candidate_modules"]] if isinstance(x.get("candidate_modules"), list) else [],
            file_path=f.file_path, resolution=i.resolution, resolved=resolved,
            resolution_method=i.resolution_method, parse=quality))
    return out, page


def call_sites_by_name(db: Session, scope: SnapshotScope, name: str, path_prefix: Optional[str], limit: int,
                       offset: int) -> tuple[CallSiteSearch, PageInfo]:
    """
    Call sites whose called name equals `name` (case-sensitive). This says nothing about which function a
    site calls: `resolved` is taken from the database and is false until a resolver stores a result.
    """
    if not isinstance(name, str) or not name.strip():
        raise InvalidArgument("name is required.")
    if len(name) > limits.CALL_NAME_MAX_CHARS:
        raise InvalidArgument(f"name must not exceed {limits.CALL_NAME_MAX_CHARS} characters.")
    if _CONTROL.search(name):
        raise InvalidArgument("name contains control characters.")
    query = _call_query(scope).where(FunctionCall.called_name == name)
    prefix = normalize_dir_path(path_prefix)
    if prefix:
        query = query.where(_in_directory(prefix))
    sites, page = _ordered_page(db, query, limit, offset)
    return CallSiteSearch(name=name, sites=sites), page
