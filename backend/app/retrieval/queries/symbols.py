"""Symbol outline, detail, lookup by name and search. Everything is scoped by repository and snapshot (through the file)."""
from __future__ import annotations

import re
import uuid
from typing import Optional

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.orm import Session

from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.parameter import Parameter
from database.models.symbol import Symbol
from database.models.variable import Variable

from .. import limits
from ..errors import InvalidArgument, NotFound
from ..pagination import make_page
from ..paths import normalize_dir_path, normalize_file_path
from ..schemas import (ParameterDetail, ParseQuality, PageInfo, SymbolBrief, SymbolCandidate, SymbolDetail,
                       SymbolMatches, SymbolMetadata, SymbolNode, SymbolOutline, VariableDetail)
from ..scope import SnapshotScope
from .files import _clean_query, _in_directory

_TYPE = re.compile(r"^[A-Za-z_]{1,30}$")
_DEF_INDEX = re.compile(r"#(\d+)$")


# ------------------------------------------------------------------------------ helpers

def _base(scope: SnapshotScope):
    """Symbols visible in the scope, with the facts of their file. The only way symbol queries start."""
    return (
        select(Symbol, File.file_path, File.language, File.parse_status, File.parse_error)
        .join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
        .where(Symbol.repo_id == scope.repo_id, File.repo_id == scope.repo_id,
               File.snapshot_id == scope.snapshot_id)
    )


def definition_index(parser_symbol_id: Optional[str]) -> int:
    """`path::name` is the first definition (0); `path::name#1`, `#2`... are repeated definitions."""
    m = _DEF_INDEX.search(parser_symbol_id or "")
    return int(m.group(1)) if m else 0


def _brief_fields(sym: Symbol, path: str, language, parse_status, parse_error) -> dict:
    return dict(
        symbol_id=str(sym.symbol_id), name=sym.symbol_name, qualified_name=sym.qualified_name,
        type=sym.symbol_type, file_path=path, language=language, start_line=sym.start_line,
        end_line=sym.end_line, visibility=sym.visibility, is_test=sym.is_test,
        parent_symbol_id=str(sym.parent_symbol_id) if sym.parent_symbol_id else None,
        parse=ParseQuality.of(parse_status, parse_error),
    )


def brief(row) -> SymbolBrief:
    return SymbolBrief(**_brief_fields(*row))


def candidate(row) -> SymbolCandidate:
    sym = row[0]
    return SymbolCandidate(**_brief_fields(*row), definition_index=definition_index(sym.parser_symbol_id),
                           decorated_start_line=sym.decorated_start_line, signature=sym.signature,
                           body_hash=sym.body_hash)


def parse_symbol_id(value) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise InvalidArgument("symbol id must be a UUID.") from None


def _str_list(v) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else []


def metadata_of(extra) -> SymbolMetadata:
    """Allow-listed keys only, with types enforced, so the contract does not depend on extractor internals."""
    e = extra if isinstance(extra, dict) else {}
    kinds = e.get("free_name_kinds")
    cands = e.get("free_name_candidates")
    return SymbolMetadata(
        tags=_str_list(e.get("tags")), modifiers=_str_list(e.get("modifiers")),
        decorators=_str_list(e.get("decorators")), base_classes=_str_list(e.get("base_classes")),
        interfaces=_str_list(e.get("interfaces")), type_parameters=_str_list(e.get("type_parameters")),
        raises=_str_list(e.get("raises")), handled_exceptions=_str_list(e.get("handled_exceptions")),
        free_names=_str_list(e.get("free_names")),
        free_name_kinds={str(k): str(v) for k, v in kinds.items()} if isinstance(kinds, dict) else {},
        free_name_candidates=({str(k): _str_list(v) for k, v in cands.items()} if isinstance(cands, dict) else {}),
        accessed_attributes=_str_list(e.get("accessed_attributes")), exported_as=_str_list(e.get("exported_as")),
    )


# ----------------------------------------------------------------------------- outline

def outline(db: Session, scope: SnapshotScope, path: str, tree: bool) -> SymbolOutline:
    norm = normalize_file_path(path)
    f = db.scalar(select(File).where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id,
                                     File.file_path == norm))
    if f is None:
        raise NotFound("File not found.")
    rows = db.scalars(
        select(Symbol).where(Symbol.repo_id == scope.repo_id, Symbol.file_id == f.file_id, Symbol.symbol_type != "JSX_ELEMENT")   # JSX elements: see entities
        .order_by(Symbol.start_line.asc().nulls_last(), Symbol.qualified_name, Symbol.symbol_id)
        .limit(limits.OUTLINE_MAX_SYMBOLS + 1)
    ).all()
    truncated = len(rows) > limits.OUTLINE_MAX_SYMBOLS
    rows = rows[: limits.OUTLINE_MAX_SYMBOLS]
    items = [SymbolBrief(**_brief_fields(s, f.file_path, f.language, f.parse_status, f.parse_error)) for s in rows]

    nested = None
    if tree:
        nodes = {i.symbol_id: SymbolNode(**i.model_dump()) for i in items}
        nested = []
        for item in items:
            node = nodes[item.symbol_id]
            parent = nodes.get(item.parent_symbol_id) if item.parent_symbol_id else None
            (parent.children if parent is not None else nested).append(node)   # orphans (truncation) become roots
        items = []
    return SymbolOutline(path=norm, parse=ParseQuality.of(f.parse_status, f.parse_error), symbols=items,
                         tree=nested, returned=len(rows), truncated=truncated)


# ------------------------------------------------------------------------------ detail

def get_symbol(db: Session, scope: SnapshotScope, symbol_id, include: set[str]) -> SymbolDetail:
    sid = parse_symbol_id(symbol_id)
    unknown = include - {"children", "variables"}
    if unknown:
        raise InvalidArgument(f"unknown include value(s): {', '.join(sorted(unknown))}.")

    calls = select(func.count()).select_from(FunctionCall).where(
        FunctionCall.repo_id == Symbol.repo_id, FunctionCall.source_symbol_id == Symbol.symbol_id
    ).correlate(Symbol).scalar_subquery()
    row = db.execute(_base(scope).add_columns(calls).where(Symbol.symbol_id == sid)).first()
    if row is None:
        raise NotFound("Symbol not found.")
    sym, path, language, pstatus, perror, call_count = row

    params = db.scalars(select(Parameter).where(Parameter.repo_id == scope.repo_id, Parameter.symbol_id == sid)
                        .order_by(Parameter.position)).all()
    parameters = [ParameterDetail(
        position=p.position, name=p.parameter_name, type=p.parameter_type, default=p.default_value,
        kind=p.parameter_kind, is_optional=bool((p.extra or {}).get("is_optional"))) for p in params]

    parent = None
    if sym.parent_symbol_id:
        prow = db.execute(_base(scope).where(Symbol.symbol_id == sym.parent_symbol_id)).first()
        parent = brief(prow) if prow else None

    children, children_truncated = None, False
    if "children" in include:
        crows = db.execute(
            _base(scope).where(Symbol.parent_symbol_id == sid)
            .order_by(Symbol.start_line.asc().nulls_last(), Symbol.qualified_name, Symbol.symbol_id)
            .limit(limits.DETAIL_MAX_CHILDREN + 1)).all()
        children_truncated = len(crows) > limits.DETAIL_MAX_CHILDREN
        children = [brief(r) for r in crows[: limits.DETAIL_MAX_CHILDREN]]

    variables, variables_truncated = None, False
    if "variables" in include:
        vrows = db.scalars(
            select(Variable).where(Variable.repo_id == scope.repo_id, Variable.symbol_id == sid)
            .order_by(Variable.line_number.asc().nulls_last(), Variable.variable_name, Variable.variable_id)
            .limit(limits.DETAIL_MAX_VARIABLES + 1)).all()
        variables_truncated = len(vrows) > limits.DETAIL_MAX_VARIABLES
        variables = []
        for v in vrows[: limits.DETAIL_MAX_VARIABLES]:
            x = v.extra or {}
            value = x.get("value")
            variables.append(VariableDetail(
                name=v.variable_name, type=v.variable_type, scope=v.scope, line=v.line_number,
                kind=x.get("kind"), is_constant=bool(x.get("is_constant")), is_final=bool(x.get("is_final")),
                value=value[: limits.VARIABLE_VALUE_MAX_CHARS] if isinstance(value, str) else None,
                defined_in=x.get("defined_in")))

    return SymbolDetail(
        **_brief_fields(sym, path, language, pstatus, perror),
        signature=sym.signature, return_type=sym.return_type, docstring=sym.docstring,
        decorated_start_line=sym.decorated_start_line, definition_index=definition_index(sym.parser_symbol_id),
        complexity=sym.complexity, body_hash=sym.body_hash, is_public=sym.is_public, parameters=parameters,
        parent=parent, children=children, children_truncated=children_truncated, variables=variables,
        variables_truncated=variables_truncated, metadata=metadata_of(sym.extra), raw_call_count=call_count)


# ---------------------------------------------------------------------------- by name

def by_name(db: Session, scope: SnapshotScope, path: str, qualified_name: str, line: Optional[int],
            definition: Optional[int]) -> SymbolMatches:
    """All definitions of `qualified_name` in the file. Never picks one silently when there are several."""
    norm = normalize_file_path(path)
    if not isinstance(qualified_name, str) or not qualified_name.strip() or len(qualified_name) > 500:
        raise InvalidArgument("qualified_name is required (at most 500 characters).")
    for value, label in ((line, "line"), (definition, "definition_index")):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise InvalidArgument(f"{label} must be a non-negative integer.")
    rows = db.execute(
        _base(scope).where(File.file_path == norm, Symbol.qualified_name == qualified_name)
        .order_by(Symbol.start_line.asc().nulls_last(), Symbol.symbol_id).limit(50)).all()
    matches = [candidate(r) for r in rows]
    total = len(matches)
    if line is not None:
        matches = [m for m in matches if m.start_line == line]
    if definition is not None:
        matches = [m for m in matches if m.definition_index == definition]
    if not matches:
        raise NotFound("Symbol not found.")
    return SymbolMatches(path=norm, qualified_name=qualified_name, matches=matches, ambiguous=total > 1)


# ------------------------------------------------------------------------------ search

def search(db: Session, scope: SnapshotScope, *, q: str, mode: str, symbol_type: Optional[str],
           language: Optional[str], path_prefix: Optional[str], is_test: Optional[bool],
           limit: int, offset: int) -> tuple[list[SymbolBrief], PageInfo]:
    needle = _clean_query(q)
    if needle is None:
        raise InvalidArgument("q is required.")
    if mode not in limits.SEARCH_MODES:
        raise InvalidArgument(f"mode must be one of {', '.join(limits.SEARCH_MODES)}.")
    if mode == "fuzzy" and len(needle) < limits.MIN_FUZZY_LENGTH:
        raise InvalidArgument(f"fuzzy search needs at least {limits.MIN_FUZZY_LENGTH} characters.")

    query = _base(scope)
    if symbol_type is not None:
        if not isinstance(symbol_type, str) or not _TYPE.match(symbol_type):
            raise InvalidArgument("type must be a symbol type such as FUNCTION or CLASS.")
        query = query.where(Symbol.symbol_type == symbol_type.upper())
    if language is not None:
        if not isinstance(language, str) or not (1 <= len(language) <= 40):
            raise InvalidArgument("language must be a short string.")
        query = query.where(File.language == language)
    prefix = normalize_dir_path(path_prefix)
    if prefix:
        query = query.where(_in_directory(prefix))
    if is_test is not None:
        if not isinstance(is_test, bool):
            raise InvalidArgument("is_test must be true or false.")
        query = query.where(Symbol.is_test == is_test)

    tie = (Symbol.qualified_name, File.file_path, Symbol.start_line.asc().nulls_last(), Symbol.symbol_id)

    if mode == "fuzzy":
        return _fuzzy(db, query, needle, tie, limit, offset)

    if mode == "text":
        tsq = func.plainto_tsquery("simple", needle)
        query = query.where(Symbol.search_vector.op("@@")(tsq)).order_by(
            func.ts_rank(Symbol.search_vector, tsq).desc(), *tie)
    else:
        exact_q, exact_n = Symbol.qualified_name == needle, Symbol.symbol_name == needle
        pre_n = Symbol.symbol_name.istartswith(needle, autoescape=True)
        pre_q = Symbol.qualified_name.istartswith(needle, autoescape=True)
        sub_n = Symbol.symbol_name.icontains(needle, autoescape=True)
        sub_q = Symbol.qualified_name.icontains(needle, autoescape=True)
        rank = case((exact_q, 0), (exact_n, 1), (pre_n, 2), (pre_q, 3), (sub_n, 4), (sub_q, 5), else_=9)
        condition = {"exact": or_(exact_q, exact_n), "prefix": or_(pre_n, pre_q),
                     "substring": or_(sub_n, sub_q), "auto": or_(sub_n, sub_q)}[mode]
        query = query.where(condition).order_by(rank, *tie)

    rows = db.execute(query.limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    return [brief(r) for r in rows], page


def _fuzzy(db: Session, query, needle: str, tie, limit: int, offset: int):
    """
    Trigram similarity on the symbol name. Bounded three ways: the index-assisted `%` operator with a
    similarity threshold, a hard cap on candidates (so deep pages are refused), and the request timeout.
    """
    if offset + limit > limits.FUZZY_CANDIDATE_CAP:
        raise InvalidArgument(f"fuzzy results are limited to the best {limits.FUZZY_CANDIDATE_CAP} matches.")
    db.execute(select(func.set_config("pg_trgm.similarity_threshold", str(limits.FUZZY_SIMILARITY_THRESHOLD), True)))
    sim = func.similarity(Symbol.symbol_name, needle)
    ranked = db.execute(
        query.with_only_columns(Symbol.symbol_id, sim.label("sim"))
        .where(Symbol.symbol_name.op("%")(needle))
        .order_by(sim.desc(), *tie).limit(offset + limit + 1)
    ).all()
    window = ranked[offset: offset + limit + 1]
    ids = [r.symbol_id for r in window[:limit]]
    by_id = {}
    if ids:
        by_id = {r[0].symbol_id: r for r in db.execute(_base_for_ids(query, ids)).all()}
    page_rows = [by_id[i] for i in ids if i in by_id]
    return [brief(r) for r in page_rows], PageInfo(limit=limit, offset=offset, returned=len(page_rows),
                                                  has_more=len(window) > limit, total=None)


def _base_for_ids(query, ids):
    """The same scoped entity query, restricted to the page's ids (filters are re-applied by `query`)."""
    return query.where(Symbol.symbol_id.in_(ids))
