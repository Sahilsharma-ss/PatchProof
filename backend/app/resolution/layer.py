"""
`LayerView`: an immutable, in-memory picture of one layer (repository + snapshot + the files of one or more
languages) built from rows. The same constructor serves the database loader and the benchmark/unit tests, so a
resolver is exercised identically in both. Rows are dicts with the column names of the stored tables.

Everything here is language-independent. Facts that only one language has (a relative-import level, global
declarations, decorators' meaning, ...) travel in each fact's `extra` mapping, which is the stored `extra` JSON of
the row; the language's own resolver is the only reader of those keys.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional


def _extra() -> Any:
    return field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True)
class FileFacts:
    file_id: uuid.UUID
    path: str
    language: str
    parse_status: str                       # PARSED | PARTIAL | FAILED | ...
    is_test: bool = False
    exports: Optional[tuple[str, ...]] = None   # names the file declares as its public surface, None when absent
    extra: Mapping[str, Any] = _extra()
    package: Optional[str] = None               # declared package / namespace (Java `package a.b;`), None when none
    module: Optional[str] = None                # the extractor's module name for the file, when it has one

    @property
    def complete(self) -> bool:
        return self.parse_status == "PARSED"

    @property
    def failed(self) -> bool:
        return self.parse_status not in ("PARSED", "PARTIAL")


@dataclass(frozen=True)
class SymbolFacts:
    symbol_id: uuid.UUID
    file_id: uuid.UUID
    parent_id: Optional[uuid.UUID]
    name: str
    qualified_name: str
    type: str                               # CLASS | FUNCTION | METHOD | INTERFACE | ENUM | ...
    start_line: int
    tags: tuple[str, ...] = ()
    base_classes: tuple[str, ...] = ()
    decorators: tuple[str, ...] = ()
    return_type: Optional[str] = None
    extra: Mapping[str, Any] = _extra()


@dataclass(frozen=True)
class ParameterFacts:
    symbol_id: uuid.UUID
    name: str
    position: int
    type_hint: Optional[str] = None
    kind: Optional[str] = None
    default: Optional[str] = None


@dataclass(frozen=True)
class VariableFacts:
    file_id: uuid.UUID
    symbol_id: Optional[uuid.UUID]
    name: str
    scope: Optional[str]                    # GLOBAL | CLASS | INSTANCE | LOCAL
    line: Optional[int]
    kind: Optional[str] = None
    value: Optional[str] = None
    value_callee: Optional[str] = None
    type_hint: Optional[str] = None
    extra: Mapping[str, Any] = _extra()     # language flags: is_constant, ...


@dataclass(frozen=True)
class ImportFacts:
    import_id: uuid.UUID
    file_id: uuid.UUID
    module: str                             # as stored, exactly as the extractor wrote it
    name: Optional[str]                     # imported name, "*" for a star import (extractor convention), else None
    alias: Optional[str]
    line: Optional[int]
    scope: str = "MODULE"                   # "MODULE" or the qualified name of the enclosing symbol
    is_conditional: bool = False
    is_type_checking: bool = False
    extra: Mapping[str, Any] = _extra()

    @property
    def is_star(self) -> bool:
        return self.name == "*"


@dataclass(frozen=True)
class CallFacts:
    call_id: uuid.UUID
    file_id: uuid.UUID
    source_symbol_id: Optional[uuid.UUID]   # None = made at module level
    called_name: str
    receiver: Optional[str]
    call_kind: Optional[str]                # NAME | ATTRIBUTE | DYNAMIC | ...
    line: Optional[int]
    callee_expr: str = ""
    arg_count: int = 0
    arguments: tuple[str, ...] = ()
    extra: Mapping[str, Any] = _extra()     # language flags: self call, lambda, constructor, ...


def _x(row: Mapping[str, Any]) -> Mapping[str, Any]:
    x = row.get("extra")
    return x if isinstance(x, dict) else {}


class LayerView:
    def __init__(self, repo_id, snapshot_id, languages: str | Iterable[str], *, files: Iterable[FileFacts],
                 symbols: Iterable[SymbolFacts] = (), variables: Iterable[VariableFacts] = (),
                 imports: Iterable[ImportFacts] = (), calls: Iterable[CallFacts] = (),
                 parameters: Iterable[ParameterFacts] = (), extra_roots: Iterable[str] = ()):
        self.repo_id = repo_id
        self.snapshot_id = snapshot_id
        self.languages: tuple[str, ...] = (languages,) if isinstance(languages, str) else tuple(languages)
        self.extra_roots = tuple(extra_roots)       # source roots declared by repository configuration, if any
        self.files: dict[uuid.UUID, FileFacts] = {f.file_id: f for f in files}
        self.files_by_path: dict[str, FileFacts] = {f.path: f for f in self.files.values()}
        self.symbols: dict[uuid.UUID, SymbolFacts] = {}
        self.symbols_by_file: dict[uuid.UUID, list[SymbolFacts]] = defaultdict(list)
        self.children: dict[Optional[uuid.UUID], list[SymbolFacts]] = defaultdict(list)    # by parent (None = top level)
        self.parameters: dict[uuid.UUID, list[ParameterFacts]] = defaultdict(list)
        self.variables_by_file: dict[uuid.UUID, list[VariableFacts]] = defaultdict(list)
        self.variables_by_symbol: dict[uuid.UUID, list[VariableFacts]] = defaultdict(list)
        self.imports: dict[uuid.UUID, ImportFacts] = {}
        self.imports_by_file: dict[uuid.UUID, list[ImportFacts]] = defaultdict(list)
        self.calls: dict[uuid.UUID, CallFacts] = {}
        self.calls_by_file: dict[uuid.UUID, list[CallFacts]] = defaultdict(list)
        for s in symbols:
            if s.file_id in self.files:
                self.symbols[s.symbol_id] = s
                self.symbols_by_file[s.file_id].append(s)
        for s in self.symbols.values():
            self.children[s.parent_id if s.parent_id in self.symbols else None].append(s)
        for p in parameters:
            if p.symbol_id in self.symbols:
                self.parameters[p.symbol_id].append(p)
        for v in variables:
            if v.file_id in self.files:
                self.variables_by_file[v.file_id].append(v)
                if v.symbol_id is not None:
                    self.variables_by_symbol[v.symbol_id].append(v)
        for i in imports:
            if i.file_id in self.files:
                self.imports[i.import_id] = i
                self.imports_by_file[i.file_id].append(i)
        for c in calls:
            if c.file_id in self.files:
                self.calls[c.call_id] = c
                self.calls_by_file[c.file_id].append(c)
        for lst in self.symbols_by_file.values():
            lst.sort(key=lambda s: (s.start_line, s.qualified_name))
        for lst in self.children.values():
            lst.sort(key=lambda s: (s.start_line, s.qualified_name))
        for lst in self.parameters.values():
            lst.sort(key=lambda p: p.position)
        for lst in self.imports_by_file.values():
            lst.sort(key=lambda i: (i.line or 0, i.module, i.name or ""))
        for lst in self.calls_by_file.values():
            lst.sort(key=lambda c: (c.line or 0, str(c.call_id)))

    def path_of(self, file_id: uuid.UUID) -> str:
        return self.files[file_id].path

    @classmethod
    def from_rows(cls, repo_id, snapshot_id, languages: str | Iterable[str], *, files: Iterable[Mapping],
                  symbols: Iterable[Mapping] = (), variables: Iterable[Mapping] = (), imports: Iterable[Mapping] = (),
                  calls: Iterable[Mapping] = (), parameters: Iterable[Mapping] = (),
                  extra_roots: Iterable[str] = ()) -> "LayerView":
        default_language = languages if isinstance(languages, str) else next(iter(languages), "")

        def file_facts(r):
            x = _x(r)
            exports = x.get("exports")
            return FileFacts(r["file_id"], r["file_path"], r.get("language") or default_language, r["parse_status"],
                             bool(r.get("is_test")),
                             tuple(str(e) for e in exports) if isinstance(exports, list) else None, x,
                             r.get("package_name"), r.get("module_name"))

        def symbol_facts(r):
            x = _x(r)
            return SymbolFacts(r["symbol_id"], r["file_id"], r.get("parent_symbol_id"), r["symbol_name"],
                               r["qualified_name"], r["symbol_type"], r["start_line"] or 0,
                               tuple(x.get("tags") or ()), tuple(x.get("base_classes") or ()),
                               tuple(x.get("decorators") or ()), r.get("return_type"), x)

        def parameter_facts(r):
            return ParameterFacts(r["symbol_id"], r["parameter_name"], r.get("position") or 0,
                                  r.get("parameter_type"), r.get("parameter_kind"), r.get("default_value"))

        def variable_facts(r):
            x = _x(r)
            return VariableFacts(r["file_id"], r.get("symbol_id"), r["variable_name"], r.get("scope"),
                                 r.get("line_number"), x.get("kind"), x.get("value"), x.get("value_callee"),
                                 r.get("variable_type"), x)

        def import_facts(r):
            x = _x(r)
            return ImportFacts(r["import_id"], r["file_id"], r["module_name"], r.get("imported_name"), r.get("alias"),
                               r.get("line_number"), x.get("scope") or "MODULE", bool(x.get("is_conditional")),
                               bool(x.get("is_type_checking")), x)

        def call_facts(r):
            x = _x(r)
            return CallFacts(r["call_id"], r["source_file_id"], r.get("source_symbol_id"), r["called_name"],
                             r.get("receiver"), r.get("call_kind"), r.get("line_number"),
                             x.get("callee_expr") or "", x.get("arg_count") or 0,
                             tuple(str(a) for a in (r.get("arguments") or ())), x)

        return cls(repo_id, snapshot_id, languages, files=[file_facts(r) for r in files],
                   symbols=[symbol_facts(r) for r in symbols], variables=[variable_facts(r) for r in variables],
                   imports=[import_facts(r) for r in imports], calls=[call_facts(r) for r in calls],
                   parameters=[parameter_facts(r) for r in parameters], extra_roots=extra_roots)
