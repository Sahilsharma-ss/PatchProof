
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath
from typing import Any, Iterator

from app.services.parser.models.parser_models import FileInfo, SymbolInfo
from app.services.parser.versions import parser_version
from app.services.test_detection import is_test_file

CONTAINER_TYPES = {"CLASS", "INTERFACE", "ENUM", "STRUCT", "TRAIT"}
UNRESOLVED_KINDS = {"UNRESOLVED", "WILDCARD", "PACKAGE"}


@dataclass
class FileContents:
    imports: list[dict[str, Any]] = field(default_factory=list)
    symbols: list[dict[str, Any]] = field(default_factory=list)
    parameters: list[dict[str, Any]] = field(default_factory=list)
    variables: list[dict[str, Any]] = field(default_factory=list)
    function_calls: list[dict[str, Any]] = field(default_factory=list)
    unresolved_references: list[dict[str, Any]] = field(default_factory=list)
    entity_references: list[dict[str, Any]] = field(default_factory=list)


def _clean(d: dict[str, Any]) -> dict[str, Any]:
    """Drop empty values. Goes into the optional `extra` JSONB column."""
    return {k: v for k, v in d.items() if v not in (None, [], {}, "")}


def _walk(
    symbols: list[SymbolInfo],
    parent: SymbolInfo | None = None,
) -> Iterator[tuple[SymbolInfo, SymbolInfo | None]]:
    for s in symbols:
        yield s, parent
        yield from _walk(s.children, s)


def is_recovered(info: FileInfo) -> bool:
    """
    The parser reported an error but still extracted something from the file. Such a file is
    stored as PARTIAL (its symbols are kept). A file with an error and nothing extracted is FAILED.
    """
    return bool(info.parse_error) and bool(
        info.symbols or info.imports or info.global_variables or info.module_calls or info.references
    )


def map_file_row(
    info: FileInfo,
    repo_id: uuid.UUID,
    file_id: uuid.UUID,
    size_bytes: int | None,
    *,
    snapshot_id: uuid.UUID | None = None,
    git_blob_sha: str | None = None,
    change_type: str = "BASE",
    old_path: str | None = None,
) -> dict[str, Any]:
    p = PurePosixPath(info.relative_path)

    return dict(
        file_id=file_id,
        repo_id=repo_id,
        snapshot_id=snapshot_id,
        file_path=info.relative_path,
        old_path=old_path,
        change_type=change_type,
        file_name=p.name[:255],
        extension=p.suffix.lower()[:50] or None,
        language=info.language,
        parser_version=parser_version(info.language),
        size_bytes=size_bytes,
        line_count=info.end_line or None,
        git_blob_sha=git_blob_sha,
        content_hash=None if (info.parse_error and not is_recovered(info)) else info.content_hash,
        is_test=is_test_file(info.relative_path, info.language),
        parse_status="PARTIAL" if is_recovered(info) else "FAILED" if info.parse_error else "PARSED",
        parse_error=(info.parse_error or None),
        module_name=info.module_name,
        package_name=info.package_name,
        extra=_clean(dict(
            docstring=info.docstring,
            exports=info.exports,
            export_targets=info.export_targets,
            directives=info.directives,
            has_main=info.has_main_guard,
            module_system=info.module_system,
            exports_opaque=info.exports_opaque or None,
            attrs=info.attributes,
            encoding=info.encoding,
            start_line=info.start_line,
            end_line=info.end_line,
        )),
    )


def map_contents(
    info: FileInfo,
    repo_id: uuid.UUID,
    file_id: uuid.UUID,
    *,
    persist_free_names: bool = True,
    symbol_id_map: dict[str, uuid.UUID] | None = None,
    file_is_test: bool | None = None,
) -> FileContents:

    out = FileContents()

    if file_is_test is None:
        file_is_test = is_test_file(info.relative_path, info.language)

    # Use an empty mapping when no existing symbol IDs are supplied.
    if symbol_id_map is None:
        symbol_id_map = {}

    for imp in info.imports:
        module = imp.module

        if imp.is_relative and imp.level and not module.startswith("."):
            module = "." * imp.level + module

        names = imp.imported_names or (["*"] if imp.is_star else [None])

        for n in names:
            out.imports.append(dict(
                repo_id=repo_id,
                file_id=file_id,
                module_name=module,
                imported_name=n,
                alias=imp.name_aliases.get(n) if n and n != "*" else imp.alias,
                line_number=imp.start_line,
                extra=_clean(dict(
                    level=imp.level,
                    is_static=imp.is_static,
                    scope=imp.scope,
                    candidate_modules=imp.candidate_modules,
                    resolved_module=imp.resolved_module,
                    is_conditional=imp.is_conditional,
                    is_type_checking=imp.is_type_checking,
                    kind=imp.kind if imp.kind != "import" else None,
                )),
            ))

    # local name -> every public name it is exported under
    exported_as: dict[str, list[str]] = {}
    for public, local in info.export_targets.items():
        exported_as.setdefault(local, []).append(public)

    # Maps parser object identity to database UUID for parent-child links.
    ids: dict[int, uuid.UUID] = {}

    for s, parent in _walk(info.symbols):

        # Reuse the existing database UUID if this parser symbol is known.
        # Otherwise, generate a new UUID.
        sid = symbol_id_map.get(s.symbol_id) if s.symbol_id else None

        if sid is None:
            sid = uuid.uuid4()

        ids[id(s)] = sid
        if s.symbol_id:
            symbol_id_map[s.symbol_id] = sid
            
        out.symbols.append(dict(
            symbol_id=sid,
            parser_symbol_id=s.symbol_id or None,
            repo_id=repo_id,
            file_id=file_id,
            parent_symbol_id=ids[id(parent)] if parent else None,
            symbol_name=s.name[:255],
            qualified_name=s.qualified_name or s.name,
            symbol_type=s.symbol_type,
            signature=s.signature or None,
            return_type=s.return_type,
            start_line=s.start_line,
            end_line=s.end_line,
            decorated_start_line=s.decorated_start_line or None,
            visibility=s.visibility,
            is_public=(s.visibility.lower() == "public") if s.visibility else None,
            is_test=file_is_test,
            docstring=s.docstring,
            body_hash=s.body_hash or None,
            complexity=s.complexity,
            extra=_clean(dict(
                modifiers=s.modifiers,
                tags=s.tags,
                decorators=s.decorators,
                base_classes=s.base_classes,
                interfaces=s.interfaces,
                free_names=s.free_names,
                free_name_kinds=s.free_name_kinds,
                free_name_candidates=s.free_name_candidates,
                accessed_attributes=s.accessed_attributes,
                exported_as=exported_as.get(s.name) if parent is None else None,
                type_parameters=s.type_parameters,
                raises=s.raises,
                handled_exceptions=s.handled_exceptions,
                class_keywords=s.class_keywords,
                global_declarations=s.global_declarations,
                nonlocal_declarations=s.nonlocal_declarations,
                attrs=s.attributes,
            )),
        ))

        for pos, p in enumerate(s.parameters):
            out.parameters.append(dict(
                repo_id=repo_id,
                symbol_id=sid,
                parameter_name=p.name,
                parameter_type=p.type_hint,
                default_value=p.default_value,
                position=pos,
                parameter_kind=p.kind,
                extra=_clean(dict(
                    is_optional=p.is_optional,
                    fields=[asdict(f) for f in p.fields],
                )),
            ))

        # Containers hold aggregated copies of their methods' attributes. A field DECLARED in the class body (`x: T;`,
        # `x = new Y()`) has no method that assigns it, so it exists only on the container: keep exactly those.
        if s.symbol_type in CONTAINER_TYPES:
            copied = {(a.name, a.scope, a.start_line, a.value) for c in s.children for a in c.instance_attributes}
            attrs = [a for a in s.instance_attributes if (a.name, a.scope, a.start_line, a.value) not in copied]
        else:
            attrs = s.instance_attributes
        seen: set[tuple] = set()

        for v in (*s.variables, *attrs):
            key = (v.name, v.scope, v.start_line, v.value)

            if key not in seen:
                seen.add(key)
                out.variables.append(_var(repo_id, file_id, sid, v))

        for c in s.calls:
            out.function_calls.append(_call(repo_id, file_id, sid, c))

        if persist_free_names:
            for name, kind in s.free_name_kinds.items():
                if kind in UNRESOLVED_KINDS:
                    out.unresolved_references.append(dict(
                        repo_id=repo_id,
                        source_symbol_id=sid,
                        reference_name=name[:255],
                        reference_type=kind,
                        line_number=s.start_line,
                        resolution_status="UNRESOLVED",
                    ))

    for v in info.global_variables:
        out.variables.append(_var(repo_id, file_id, None, v))

    for c in info.module_calls:
        out.function_calls.append(_call(repo_id, file_id, None, c))

    for r in info.references:
        owner = symbol_id_map.get(r.owner) if r.owner else None
        out.entity_references.append(dict(
            repo_id=repo_id,
            file_id=file_id,
            source_symbol_id=owner,
            ref_kind=r.kind,
            ref_name=r.name,
            qualifier=r.qualifier,
            line_number=r.start_line,
            is_dynamic=r.dynamic,
            extra=_clean(dict(end_line=r.end_line, column=r.column, **r.attributes)),
        ))

    return out


def _var(repo_id, file_id, symbol_id, v) -> dict[str, Any]:
    return dict(
        repo_id=repo_id,
        file_id=file_id,
        symbol_id=symbol_id,
        variable_name=v.name,
        variable_type=v.type_hint,
        scope=v.scope,
        line_number=v.start_line,
        extra=_clean(dict(
            value=v.value,
            kind=v.kind,
            is_constant=v.is_constant,
            is_final=v.is_final,
            defined_in=v.defined_in,
            source=v.source,
            default_value=v.default_value,
            is_optional=v.is_optional,
            end_line=v.end_line,
            value_callee=v.value_callee,
            is_private=v.is_private or None,
        )),
    )


def _call(repo_id, file_id, symbol_id, c) -> dict[str, Any]:
    return dict(
        repo_id=repo_id,
        source_file_id=file_id,
        source_symbol_id=symbol_id,
        called_name=c.called_name or c.callee_expr or "<dynamic>",
        receiver=c.receiver,
        call_kind=c.call_kind,
        arguments=list(c.arguments),
        line_number=c.start_line,
        extra=_clean(dict(
            callee_expr=c.callee_expr,
            arg_count=c.arg_count,
            keyword_names=c.keyword_names,
            column=c.column,
            is_await=c.is_await,
            is_self_call=c.is_self_call,
            is_super_call=c.is_super_call,
            is_constructor=c.is_constructor,
            is_method_ref=c.is_method_ref,
            in_lambda=c.in_lambda,
            lambda_params=c.lambda_params,
            comprehension_vars=c.comprehension_vars,
        )),
    )
