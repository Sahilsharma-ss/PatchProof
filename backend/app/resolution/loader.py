"""Builds a LayerView from the database: one bulk SELECT per table, no per-row queries. Language-independent."""
from __future__ import annotations

from typing import Iterable

from sqlalchemy import column, func, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from database.models import EntityReference, File, FunctionCall, Import, Parameter, Snapshot, Symbol, Variable

from .layer import LayerView

_FILE_COLS = (File.file_id, File.file_path, File.language, File.parse_status, File.is_test, File.extra, File.package_name, File.module_name)


def _rows(db: Session, stmt):
    return [dict(r._mapping) for r in db.execute(stmt)]


def layer_condition(db: Session, repo_id, snapshot_id):
    """
    Which files belong to the layer: the snapshot's own files for MAIN / REBUILD, and `effective_files` (the PR's files plus
    the base files it did not replace or delete) for a PR layer.
    """
    kind = db.scalar(select(Snapshot.kind).where(Snapshot.repo_id == repo_id, Snapshot.snapshot_id == snapshot_id))
    if kind == "PR":
        ef = func.effective_files(snapshot_id).table_valued(column("file_id", PG_UUID(as_uuid=True)))
        return File.file_id.in_(select(ef.c.file_id))
    return File.snapshot_id == snapshot_id


def snapshot_languages(db: Session, repo_id, snapshot_id) -> set[str]:
    return {lang for (lang,) in db.execute(select(File.language).where(
        File.repo_id == repo_id, layer_condition(db, repo_id, snapshot_id)).distinct()) if lang}


def load_layer(db: Session, repo_id, snapshot_id, languages: str | Iterable[str], *, with_calls: bool = False,
               with_refs: bool = False, ref_kinds: Iterable[str] | None = None,
               context_languages: Iterable[str] = (), index_all_files: bool = False) -> LayerView:
    """
    The files of one snapshot in the given language(s), and everything beneath them. Calls and parameters are only
    read when `with_calls` (they are the largest tables). A PR layer must
    read `effective_files(snapshot_id)` instead (design doc 08, section 11): `layer_condition` does that for a PR layer.
    """
    langs = (languages,) if isinstance(languages, str) else tuple(languages)
    ctx_langs = tuple(l for l in context_languages if l not in langs)
    snap = db.scalar(select(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.snapshot_id == snapshot_id))
    if snap is None:
        raise ValueError("snapshot does not belong to this repository")
    layer = layer_condition(db, repo_id, snapshot_id)      # a REBUILD shadow is a full snapshot; a PR layer is layered

    in_layer = (File.repo_id == repo_id, layer, File.language.in_(langs))
    files = _rows(db, select(*_FILE_COLS).where(*in_layer))
    # Context files (design doc 17, section 7): other languages' files whose DECLARATIONS (symbols, variables,
    # imports) are read so that this language's references can reach them. Their own references are not resolved here.
    # `index_all_files` additionally lists every other file of the snapshot (path, language, status) WITHOUT its children.
    ctx_where = ((File.language.notin_(langs) | File.language.is_(None)) if index_all_files else File.language.in_(ctx_langs))
    context_files = (_rows(db, select(*_FILE_COLS).where(File.repo_id == repo_id, layer, ctx_where))
                     if (ctx_langs or index_all_files) else [])
    reach = (File.repo_id == repo_id, layer, File.language.in_(langs + ctx_langs))

    def children(model, key, *cols, where=in_layer):
        return _rows(db, select(*cols).join(
            File, (File.repo_id == model.repo_id) & (File.file_id == key)).where(model.repo_id == repo_id, *where))

    symbols = children(Symbol, Symbol.file_id, Symbol.symbol_id, Symbol.file_id, Symbol.parent_symbol_id,
                       Symbol.symbol_name, Symbol.qualified_name, Symbol.symbol_type, Symbol.start_line,
                       Symbol.return_type, Symbol.extra, where=reach)
    variables = children(Variable, Variable.file_id, Variable.file_id, Variable.symbol_id, Variable.variable_name,
                         Variable.variable_type, Variable.scope, Variable.line_number, Variable.extra, where=reach)
    imports = children(Import, Import.file_id, Import.import_id, Import.file_id, Import.module_name,
                       Import.imported_name, Import.alias, Import.line_number, Import.extra, where=reach)
    calls: list = []
    parameters: list = []
    if with_calls:
        calls = children(FunctionCall, FunctionCall.source_file_id, FunctionCall.call_id,
                         FunctionCall.source_file_id, FunctionCall.source_symbol_id, FunctionCall.called_name,
                         FunctionCall.receiver, FunctionCall.call_kind, FunctionCall.arguments,
                         FunctionCall.line_number, FunctionCall.extra)
        parameters = _rows(db, select(Parameter.symbol_id, Parameter.parameter_name, Parameter.position,
                                      Parameter.parameter_type, Parameter.parameter_kind, Parameter.default_value)
                           .join(Symbol, (Symbol.repo_id == Parameter.repo_id) & (Symbol.symbol_id == Parameter.symbol_id))
                           .join(File, (File.repo_id == Symbol.repo_id) & (File.file_id == Symbol.file_id))
                           .where(Parameter.repo_id == repo_id, *reach))
    references: list = []
    if with_refs:
        kind_filter = (EntityReference.ref_kind.in_(tuple(ref_kinds)),) if ref_kinds is not None else ()
        references = children(EntityReference, EntityReference.file_id, EntityReference.ref_id, EntityReference.file_id,
                              EntityReference.source_symbol_id, EntityReference.ref_kind, EntityReference.ref_name,
                              EntityReference.qualifier, EntityReference.line_number, EntityReference.is_dynamic,
                              EntityReference.extra, where=(*in_layer, *kind_filter))
    return LayerView.from_rows(repo_id, snapshot_id, langs, files=files, symbols=symbols, variables=variables,
                               imports=imports, calls=calls, parameters=parameters, references=references,
                               context_files=context_files)
