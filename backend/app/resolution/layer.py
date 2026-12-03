"""
`LayerView`: an immutable, in-memory picture of one layer (repository + snapshot + language) built from rows.
The same constructor serves the database loader and the benchmark/unit tests, so a resolver is exercised
identically in both. Rows are dicts with the column names of the stored tables.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional


@dataclass(frozen=True)
class FileFacts:
    file_id: uuid.UUID
    path: str
    language: str
    parse_status: str                       # PARSED | PARTIAL | FAILED | ...
    is_test: bool = False
    exports: Optional[tuple[str, ...]] = None   # literal __all__, None when absent

    @property
    def complete(self) -> bool:
        return self.parse_status == "PARSED"

    @property
    def failed(self) -> bool:
        return self.parse_status != "PARSED" and self.parse_status != "PARTIAL"


@dataclass(frozen=True)
class SymbolFacts:
    symbol_id: uuid.UUID
    file_id: uuid.UUID
    parent_id: Optional[uuid.UUID]
    name: str
    qualified_name: str
    type: str
    start_line: int
    tags: tuple[str, ...] = ()
    base_classes: tuple[str, ...] = ()
    decorators: tuple[str, ...] = ()
    return_type: Optional[str] = None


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


@dataclass(frozen=True)
class ImportFacts:
    import_id: uuid.UUID
    file_id: uuid.UUID
    module: str                             # as stored: relative modules keep their leading dots
    name: Optional[str]                     # imported name, "*" for a star import, None for `import x`
    alias: Optional[str]
    line: Optional[int]
    level: int = 0
    scope: str = "MODULE"
    is_conditional: bool = False
    is_type_checking: bool = False

    @property
    def is_star(self) -> bool:
        return self.name == "*"

    @property
    def bound_name(self) -> Optional[str]:
        """The name this statement binds in its scope (None for a star import)."""
        if self.is_star:
            return None
        if self.name:                                   # from m import n [as a]
            return self.alias or self.name
        return self.alias or self.module.split(".")[0]  # import a.b.c [as x]


def _x(row: Mapping[str, Any]) -> Mapping[str, Any]:
    x = row.get("extra")
    return x if isinstance(x, dict) else {}


class LayerView:
    def __init__(self, repo_id, snapshot_id, language: str, *, files: Iterable[FileFacts],
                 symbols: Iterable[SymbolFacts] = (), variables: Iterable[VariableFacts] = (),
                 imports: Iterable[ImportFacts] = (), extra_roots: Iterable[str] = ()):
        self.repo_id = repo_id
        self.snapshot_id = snapshot_id
        self.language = language
        self.extra_roots = tuple(extra_roots)       # import roots declared by repository config (not read in R2)
        self.files: dict[uuid.UUID, FileFacts] = {f.file_id: f for f in files}
        self.files_by_path: dict[str, FileFacts] = {f.path: f for f in self.files.values()}
        self.symbols: dict[uuid.UUID, SymbolFacts] = {}
        self.symbols_by_file: dict[uuid.UUID, list[SymbolFacts]] = defaultdict(list)
        self.variables_by_file: dict[uuid.UUID, list[VariableFacts]] = defaultdict(list)
        self.imports: dict[uuid.UUID, ImportFacts] = {}
        self.imports_by_file: dict[uuid.UUID, list[ImportFacts]] = defaultdict(list)
        for s in symbols:
            if s.file_id in self.files:
                self.symbols[s.symbol_id] = s
                self.symbols_by_file[s.file_id].append(s)
        for v in variables:
            if v.file_id in self.files:
                self.variables_by_file[v.file_id].append(v)
        for i in imports:
            if i.file_id in self.files:
                self.imports[i.import_id] = i
                self.imports_by_file[i.file_id].append(i)
        for lst in self.symbols_by_file.values():
            lst.sort(key=lambda s: (s.start_line, s.qualified_name))
        for lst in self.imports_by_file.values():
            lst.sort(key=lambda i: (i.line or 0, i.module, i.name or ""))

    def path_of(self, file_id: uuid.UUID) -> str:
        return self.files[file_id].path

    @classmethod
    def from_rows(cls, repo_id, snapshot_id, language: str, *, files: Iterable[Mapping], symbols: Iterable[Mapping] = (),
                  variables: Iterable[Mapping] = (), imports: Iterable[Mapping] = (),
                  extra_roots: Iterable[str] = ()) -> "LayerView":
        def file_facts(r):
            exports = _x(r).get("exports")
            return FileFacts(r["file_id"], r["file_path"], r.get("language") or language, r["parse_status"],
                             bool(r.get("is_test")),
                             tuple(str(e) for e in exports) if isinstance(exports, list) else None)

        def symbol_facts(r):
            x = _x(r)
            return SymbolFacts(r["symbol_id"], r["file_id"], r.get("parent_symbol_id"), r["symbol_name"],
                               r["qualified_name"], r["symbol_type"], r["start_line"] or 0,
                               tuple(x.get("tags") or ()), tuple(x.get("base_classes") or ()),
                               tuple(x.get("decorators") or ()), r.get("return_type"))

        def variable_facts(r):
            x = _x(r)
            return VariableFacts(r["file_id"], r.get("symbol_id"), r["variable_name"], r.get("scope"),
                                 r.get("line_number"), x.get("kind"), x.get("value"), x.get("value_callee"),
                                 r.get("variable_type"))

        def import_facts(r):
            x = _x(r)
            module = r["module_name"]
            level = x.get("level")
            if not isinstance(level, int) or isinstance(level, bool):
                level = len(module) - len(module.lstrip("."))
            return ImportFacts(r["import_id"], r["file_id"], module, r.get("imported_name"), r.get("alias"),
                               r.get("line_number"), level, x.get("scope") or "MODULE",
                               bool(x.get("is_conditional")), bool(x.get("is_type_checking")))

        return cls(repo_id, snapshot_id, language, files=[file_facts(r) for r in files],
                   symbols=[symbol_facts(r) for r in symbols], variables=[variable_facts(r) for r in variables],
                   imports=[import_facts(r) for r in imports], extra_roots=extra_roots)
