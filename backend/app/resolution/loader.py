"""Builds a LayerView from the database: one bulk SELECT per table, no per-row queries."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import File, Import, Snapshot, Symbol, Variable

from .layer import LayerView

_FILE_COLS = (File.file_id, File.file_path, File.language, File.parse_status, File.is_test, File.extra)


def _rows(db: Session, stmt):
    return [dict(r._mapping) for r in db.execute(stmt)]


def load_layer(db: Session, repo_id, snapshot_id, language: str = "python") -> LayerView:
    """
    The files of one snapshot (and everything beneath them) in one language. Only MAIN snapshots are loaded
    for now: a PR layer must read `effective_files(snapshot_id)` instead (design doc 08, section 11) and that
    is built with Step 5, so it is refused rather than approximated.
    """
    snap = db.scalar(select(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.snapshot_id == snapshot_id))
    if snap is None:
        raise ValueError("snapshot does not belong to this repository")
    if snap.kind != "MAIN":
        raise NotImplementedError("reference resolution of PR layers is not implemented (Step 5)")

    in_layer = (File.repo_id == repo_id, File.snapshot_id == snapshot_id, File.language == language)
    files = _rows(db, select(*_FILE_COLS).where(*in_layer))

    def children(model, *cols):
        return _rows(db, select(*cols).join(
            File, (File.repo_id == model.repo_id) & (File.file_id == model.file_id)).where(
            model.repo_id == repo_id, *in_layer))

    symbols = children(Symbol, Symbol.symbol_id, Symbol.file_id, Symbol.parent_symbol_id, Symbol.symbol_name,
                       Symbol.qualified_name, Symbol.symbol_type, Symbol.start_line, Symbol.return_type, Symbol.extra)
    variables = children(Variable, Variable.file_id, Variable.symbol_id, Variable.variable_name, Variable.variable_type,
                         Variable.scope, Variable.line_number, Variable.extra)
    imports = children(Import, Import.import_id, Import.file_id, Import.module_name, Import.imported_name,
                       Import.alias, Import.line_number, Import.extra)
    return LayerView.from_rows(repo_id, snapshot_id, language, files=files, symbols=symbols, variables=variables,
                               imports=imports)
