"""File listing, directory navigation and file metadata (all scoped by repository and snapshot)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import case, func, literal, select
from sqlalchemy.orm import Session

from database.enums import PARSE_STATUSES
from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.symbol import Symbol

from ..errors import InvalidArgument, NotFound
from ..limits import MAX_QUERY_LENGTH
from ..pagination import make_page
from ..paths import normalize_dir_path, normalize_file_path
from ..schemas import DirectoryListing, DirectoryNode, FileDetail, FileEntry, PageInfo, ParseQuality
from ..scope import SnapshotScope, layer_files


def file_entry(f: File) -> FileEntry:
    return FileEntry(
        path=f.file_path, name=f.file_name, extension=f.extension, language=f.language,
        size_bytes=f.size_bytes, line_count=f.line_count, is_test=f.is_test,
        module_name=f.module_name, package_name=f.package_name, blob_sha=f.git_blob_sha,
        parse=ParseQuality.of(f.parse_status, f.parse_error),
    )


def _in_directory(prefix: str):
    """Files at any depth below the directory. `src` matches `src/a.py` but never `src2/a.py`."""
    if prefix == "":
        return literal(True)
    return File.file_path.startswith(prefix + "/", autoescape=True)


def _clean_query(q: Optional[str]) -> Optional[str]:
    if q is None:
        return None
    if not isinstance(q, str):
        raise InvalidArgument("q must be a string.")
    q = q.strip()
    if not q:
        return None
    if len(q) > MAX_QUERY_LENGTH:
        raise InvalidArgument(f"q must not exceed {MAX_QUERY_LENGTH} characters.")
    if any(ord(c) < 32 or ord(c) == 127 for c in q):
        raise InvalidArgument("q contains control characters.")
    return q


def list_files(db: Session, scope: SnapshotScope, *, path_prefix: Optional[str], language: Optional[str],
               parse_status: Optional[str], is_test: Optional[bool], q: Optional[str],
               limit: int, offset: int) -> tuple[list[FileEntry], PageInfo]:
    query = layer_files(scope)
    prefix = normalize_dir_path(path_prefix)
    if prefix:
        query = query.where(_in_directory(prefix))
    if language is not None:
        if not isinstance(language, str) or not (1 <= len(language) <= 40):
            raise InvalidArgument("language must be a short string.")
        query = query.where(File.language == language)
    if parse_status is not None:
        if parse_status not in PARSE_STATUSES:
            raise InvalidArgument(f"parse_status must be one of {', '.join(PARSE_STATUSES)}.")
        query = query.where(File.parse_status == parse_status)
    if is_test is not None:
        if not isinstance(is_test, bool):
            raise InvalidArgument("is_test must be true or false.")
        query = query.where(File.is_test == is_test)
    text = _clean_query(q)
    if text is not None:
        query = query.where(File.file_path.icontains(text, autoescape=True))

    rows = db.scalars(query.order_by(File.file_path).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    return [file_entry(f) for f in rows], page


def get_directory(db: Session, scope: SnapshotScope, path: Optional[str], limit: int,
                  offset: int) -> tuple[DirectoryListing, PageInfo]:
    """
    One level of the tree. Entries are grouped in the database by the first path segment below `path`;
    directories come first, then files, each by name. Two queries: the grouped page, then the file rows
    for the file entries of that page.
    """
    prefix = normalize_dir_path(path)
    skip = len(prefix) + 1 if prefix else 0                       # characters before the relative path
    rest = func.substr(File.file_path, skip + 1)
    name = func.split_part(rest, "/", 1)
    is_dir = func.strpos(rest, "/") > 0

    grouped = (
        select(name.label("name"), is_dir.label("is_dir"), func.count().label("file_count"))
        .where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id, _in_directory(prefix))
        .group_by(name, is_dir)
        .order_by(case((is_dir, 0), else_=1), name)
        .limit(limit + 1).offset(offset)
    )
    entries = db.execute(grouped).all()
    if not entries and prefix and offset == 0:
        raise NotFound("Directory not found.")
    entries, page = make_page(entries, limit, offset)

    join = lambda n: f"{prefix}/{n}" if prefix else n             # noqa: E731
    dirs = [DirectoryNode(name=e.name, path=join(e.name), file_count=e.file_count) for e in entries if e.is_dir]
    file_paths = [join(e.name) for e in entries if not e.is_dir]
    files: list[FileEntry] = []
    if file_paths:
        found = db.scalars(layer_files(scope).where(File.file_path.in_(file_paths)).order_by(File.file_path)).all()
        files = [file_entry(f) for f in found]
    return DirectoryListing(path=prefix, directories=dirs, files=files), page


def get_file(db: Session, scope: SnapshotScope, path: str) -> FileDetail:
    norm = normalize_file_path(path)
    # JSX / TSX elements are entities of a programming-language file (docs/17): they are counted apart so a component file's symbol count is still
    # its functions and classes.
    symbols = select(func.count()).select_from(Symbol).where(
        Symbol.repo_id == File.repo_id, Symbol.file_id == File.file_id, Symbol.symbol_type != "JSX_ELEMENT").correlate(File).scalar_subquery()
    jsx = select(func.count()).select_from(Symbol).where(
        Symbol.repo_id == File.repo_id, Symbol.file_id == File.file_id, Symbol.symbol_type == "JSX_ELEMENT").correlate(File).scalar_subquery()
    imports = select(func.count()).select_from(Import).where(
        Import.repo_id == File.repo_id, Import.file_id == File.file_id).correlate(File).scalar_subquery()
    calls = select(func.count()).select_from(FunctionCall).where(
        FunctionCall.repo_id == File.repo_id, FunctionCall.source_file_id == File.file_id
    ).correlate(File).scalar_subquery()

    row = db.execute(
        select(File, symbols, imports, calls, jsx)
        .where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id, File.file_path == norm)
    ).first()
    if row is None:
        raise NotFound("File not found.")
    f, n_symbols, n_imports, n_calls, n_jsx = row

    extra = f.extra if isinstance(f.extra, dict) else {}
    exports = extra.get("exports")
    targets = extra.get("export_targets")
    directives = extra.get("directives")
    base = file_entry(f).model_dump()
    return FileDetail(
        **base,
        exports=[str(x) for x in exports] if isinstance(exports, list) else [],
        export_targets={str(k): str(v) for k, v in targets.items()} if isinstance(targets, dict) else {},
        directives=[str(x) for x in directives] if isinstance(directives, list) else [],
        encoding=extra.get("encoding") if isinstance(extra.get("encoding"), str) else None,
        module_docstring=extra.get("docstring") if isinstance(extra.get("docstring"), str) else None,
        has_main=bool(extra.get("has_main")),
        symbol_count=n_symbols, import_count=n_imports, call_count=n_calls, jsx_element_count=n_jsx,
    )
