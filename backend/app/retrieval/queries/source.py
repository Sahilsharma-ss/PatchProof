"""File and symbol source from Git. Database rows say WHAT to read; Git provides the bytes (see git_source)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models.file import File
from database.models.symbol import Symbol

from .. import limits
from ..errors import InvalidArgument, NotFound, SourceNotText, SourceUnavailable
from ..git_source import GitSourceReader
from ..lines import codec_for, decode, is_wide_encoding, split_lines, uses_python_rule
from ..paths import normalize_file_path
from ..schemas import ParseQuality, SourceSlice, SymbolSource
from ..scope import SnapshotScope
from .symbols import parse_symbol_id


def _int(value, name: str, minimum: int, maximum: Optional[int] = None) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidArgument(f"{name} must be an integer.")
    if value < minimum or (maximum is not None and value > maximum):
        raise InvalidArgument(f"{name} must be {minimum} or more" + (f" and at most {maximum}." if maximum else "."))
    return value


def _file_row(db: Session, scope: SnapshotScope, path: str) -> File:
    f = db.scalar(select(File).where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id,
                                     File.file_path == path))
    if f is None:
        raise NotFound("File not found.")
    return f


def _read(reader: GitSourceReader, scope: SnapshotScope, f: File):
    blob = reader.read_blob(commit_sha=scope.commit_sha, path=f.file_path, blob_sha=f.git_blob_sha)
    extra = f.extra if isinstance(f.extra, dict) else {}
    codec = codec_for(extra.get("encoding"))
    if is_wide_encoding(codec):
        raise SourceNotText("The file uses a wide encoding that cannot be sliced by line.")
    return blob, codec


def _slice(f: File, scope: SnapshotScope, blob, codec: str, *, start: int, end: Optional[int], max_lines: int,
           requested_start: Optional[int] = None, requested_end: Optional[int] = None) -> SourceSlice:
    lines = split_lines(blob.data, f.language)
    total = len(lines)
    if total == 0:
        start_out, end_out, chunk = 1, 0, []
        wanted = 0
    else:
        if start > total:
            raise InvalidArgument(f"start_line {start} is beyond the end of the file ({total} lines).")
        stop = total if end is None else min(end, total)
        wanted = max(stop - start + 1, 0)
        stop_limited = min(stop, start + max_lines - 1)
        chunk = lines[start - 1: stop_limited]
        start_out, end_out = start, stop_limited
    omitted = max(wanted - len(chunk), 0)
    # Response size guard: never return more than SOURCE_HARD_BYTES of text.
    size, kept = 0, []
    for ln in chunk:
        if size + len(ln) > limits.SOURCE_HARD_BYTES and kept:
            break
        kept.append(ln)
        size += len(ln)
    if len(kept) < len(chunk):
        omitted += len(chunk) - len(kept)
        end_out = start_out + len(kept) - 1
    raw = b"".join(kept)
    text = decode(raw, codec)
    try:
        raw.decode(codec)
        lossy = False
    except UnicodeDecodeError:
        lossy = True
    return SourceSlice(
        path=f.file_path, language=f.language, commit_sha=scope.commit_sha, blob_sha=blob.blob_sha,
        integrity=blob.integrity, encoding=codec, decoding_lossy=lossy, line_rule="python" if uses_python_rule(f.language) else "lf",
        requested_start_line=requested_start if requested_start is not None else start,
        requested_end_line=requested_end if requested_end is not None else end,
        start_line=start_out, end_line=end_out, total_lines=total, truncated=omitted > 0,
        lines_omitted=omitted, text=text, parse=ParseQuality.of(f.parse_status, f.parse_error))


def file_source(db: Session, scope: SnapshotScope, reader: GitSourceReader, path: str,
                start_line: Optional[int], end_line: Optional[int]) -> SourceSlice:
    norm = normalize_file_path(path)
    start = _int(start_line, "start_line", 1) or 1
    end = _int(end_line, "end_line", 1)
    if end is not None and end < start:
        raise InvalidArgument("end_line must not be less than start_line.")
    f = _file_row(db, scope, norm)
    blob, codec = _read(reader, scope, f)
    return _slice(f, scope, blob, codec, start=start, end=end, max_lines=limits.SOURCE_MAX_LINES,
                  requested_start=start_line if start_line is not None else 1, requested_end=end_line)


def symbol_source(db: Session, scope: SnapshotScope, reader: GitSourceReader, symbol_id,
                  context_lines: Optional[int]) -> SymbolSource:
    sid = parse_symbol_id(symbol_id)
    ctx = _int(context_lines, "context_lines", 0, limits.SYMBOL_CONTEXT_MAX_LINES) or 0
    row = db.execute(
        select(Symbol, File).join(File, (File.repo_id == Symbol.repo_id) & (File.file_id == Symbol.file_id))
        .where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id, Symbol.symbol_id == sid)
    ).first()
    if row is None:
        raise NotFound("Symbol not found.")
    sym, f = row
    if sym.start_line is None or sym.end_line is None:
        raise SourceUnavailable("NO_LINE_RANGE", "The symbol has no recorded line range.")
    sym_start = sym.decorated_start_line or sym.start_line
    sym_end = sym.end_line

    blob, codec = _read(reader, scope, f)
    total = len(split_lines(blob.data, f.language))
    if sym_start > total or sym_end > total:
        raise SourceUnavailable("LINES_OUT_OF_RANGE",
                                "The stored line range is outside the file content Git returned.")
    body_last = min(sym_end, sym_start + limits.SYMBOL_SOURCE_MAX_LINES - 1)
    cut = sym_end - body_last                              # symbol lines left out by the cap
    first = max(sym_start - ctx, 1)
    last = min(sym_end + ctx, total) if cut == 0 else body_last
    base = _slice(f, scope, blob, codec, start=first, end=last, max_lines=limits.SOURCE_MAX_LINES + 2 * ctx)
    if cut:
        base = base.model_copy(update={"truncated": True, "lines_omitted": base.lines_omitted + cut,
                                       "requested_end_line": min(sym_end + ctx, total)})
    return SymbolSource(
        **base.model_dump(), symbol_id=str(sym.symbol_id), qualified_name=sym.qualified_name,
        symbol_type=sym.symbol_type, symbol_start_line=sym_start, symbol_end_line=sym_end,
        context_before=sym_start - first, context_after=max(base.end_line - sym_end, 0))
