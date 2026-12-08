"""
The raw references and symbols of a fixture exactly as the pipeline would persist them: the language's real
extractor (through its descriptor) followed by the real row mapper. No database is needed. Language-independent.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path

from app.resolution.layer import LayerView
from app.services.row_mapper import is_recovered, map_contents, map_file_row

from .languages import BenchmarkLanguage, language_of_fixture


@dataclass(frozen=True)
class Site:
    path: str
    line: int
    ref_kind: str
    key: str
    index: int
    column: int = 0
    call_kind: str | None = None
    receiver: str | None = None
    called_name: str | None = None
    source_symbol: str | None = None     # qualified name of the enclosing symbol, None = module level
    file_status: str = "PARSED"

    @property
    def id(self) -> tuple:
        return (self.path, self.line, self.ref_kind, self.key, self.index)


@dataclass(frozen=True)
class SymbolRow:
    path: str
    qualname: str
    name: str
    symbol_type: str
    start_line: int


@dataclass
class FixtureFacts:
    name: str
    root: Path
    language: BenchmarkLanguage
    files: dict[str, str] = field(default_factory=dict)      # path -> PARSED | PARTIAL | FAILED
    sites: list[Site] = field(default_factory=list)
    symbols: list[SymbolRow] = field(default_factory=list)
    view: LayerView | None = None                                  # what a resolver reads (same rows as the database)
    import_ids: dict[tuple, uuid.UUID] = field(default_factory=dict)   # import site id -> import_id in the view
    call_ids: dict[tuple, uuid.UUID] = field(default_factory=dict)     # call site id -> call_id in the view
    base_ids: dict[tuple, tuple] = field(default_factory=dict)         # base site id -> (class symbol_id, index)
    cache: dict = field(default_factory=dict)                      # per-fixture memo for predictors


def _status(info) -> str:
    return "PARTIAL" if is_recovered(info) else "FAILED" if info.parse_error else "PARSED"


def load_facts(fixture_dir: Path, lang: BenchmarkLanguage | None = None) -> FixtureFacts:
    lang = lang or language_of_fixture(fixture_dir)
    facts = FixtureFacts(fixture_dir.name, fixture_dir, lang)
    repo_id = uuid.uuid4()
    file_rows, symbol_rows, variable_rows, import_rows, call_rows, parameter_rows = [], [], [], [], [], []
    for info in sorted(lang.parse(fixture_dir), key=lambda i: i.relative_path):
        path = info.relative_path
        status = _status(info)
        facts.files[path] = status
        file_id = uuid.uuid4()
        file_rows.append(map_file_row(info, repo_id, file_id, None))
        c = map_contents(info, repo_id, file_id)
        symbol_rows += c.symbols
        variable_rows += c.variables
        parameter_rows += c.parameters
        by_id = {s["symbol_id"]: s for s in c.symbols}
        for s in c.symbols:
            facts.symbols.append(SymbolRow(path, s["qualified_name"], s["symbol_name"],
                                           s["symbol_type"], s["start_line"]))
        counts: dict = {}
        for s in c.symbols:
            extra = s.get("extra") or {}
            for bi, text in enumerate([*(extra.get("base_classes") or ()), *(extra.get("interfaces") or ())]):
                k = (path, s["start_line"], "base", text)
                idx = counts.get(k, 0)
                counts[k] = idx + 1
                site = Site(path, s["start_line"], "base", text, idx, 0, None, None, text, s["qualified_name"], status)
                facts.sites.append(site)
                facts.base_ids[site.id] = (s["symbol_id"], bi)
        calls = sorted(c.function_calls, key=lambda r: (r["line_number"] or 0, (r["extra"] or {}).get("column", 0)))
        for r in calls:
            x = r["extra"] or {}
            key = x.get("callee_expr") or r["called_name"]
            k = (path, r["line_number"], "call", key)
            idx = counts.get(k, 0)
            counts[k] = idx + 1
            sym = by_id.get(r["source_symbol_id"])
            site = Site(path, r["line_number"], "call", key, idx, x.get("column", 0), r["call_kind"], r["receiver"],
                        r["called_name"], sym["qualified_name"] if sym else None, status)
            facts.sites.append(site)
            row = dict(r, call_id=uuid.uuid4())
            call_rows.append(row)
            facts.call_ids[site.id] = row["call_id"]
        for r in sorted(c.imports, key=lambda r: r["line_number"] or 0):
            key = r["module_name"] + (f":{r['imported_name']}" if r["imported_name"] else "")
            k = (path, r["line_number"], "import", key)
            idx = counts.get(k, 0)
            counts[k] = idx + 1
            site = Site(path, r["line_number"], "import", key, idx, 0, None, None, r["imported_name"], None, status)
            facts.sites.append(site)
            row = dict(r, import_id=uuid.uuid4())
            import_rows.append(row)
            facts.import_ids[site.id] = row["import_id"]
    facts.view = LayerView.from_rows(repo_id, uuid.uuid4(), lang.file_languages, files=file_rows, symbols=symbol_rows,
                                     variables=variable_rows, imports=import_rows, calls=call_rows,
                                     parameters=parameter_rows)
    return facts
