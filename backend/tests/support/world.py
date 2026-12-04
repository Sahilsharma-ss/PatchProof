"""
A tiny repository on disk -> parsed by the real extractors -> mapped by the real row mapper -> a LayerView, with no database.
Used by the HTML / CSS / SQL / cross-language tests. `World(tmp_path, {"a.html": "..."}).refs` are the entity-reference rows a
resolver reads; `resolve(ResolverClass)` runs it and indexes the results by (path, kind, name, nth).
"""
from __future__ import annotations

import textwrap
import uuid
from pathlib import Path
from typing import Iterable, Optional

from app.resolution.layer import LayerView
from app.services.parser.parser_manager import ParserManager
from app.services.row_mapper import is_recovered, map_contents, map_file_row


class World:
    def __init__(self, root: Path, files: dict[str, str], languages: Optional[Iterable[str]] = None,
                 view_languages: Optional[Iterable[str]] = None):
        self.root = Path(root) / "repo"
        for rel, code in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(code).lstrip("\n") if rel.endswith((".py",)) else code, encoding="utf-8")
        self._load(languages, view_languages)

    @classmethod
    def from_dir(cls, directory, languages: Optional[Iterable[str]] = None, view_languages: Optional[Iterable[str]] = None) -> "World":
        """A World over an existing directory (a fixture or a downloaded corpus); nothing is copied or written."""
        w = cls.__new__(cls)
        w.root = Path(directory)
        w._load(languages, view_languages)
        return w

    def _load(self, languages, view_languages) -> None:
        result = ParserManager(repo_root=self.root).parse_repository(languages=languages)
        self.infos = {i.relative_path: i for i in result.files}
        repo_id = uuid.uuid4()
        rows = dict(files=[], symbols=[], variables=[], imports=[], calls=[], parameters=[], references=[])
        self.file_ids: dict[str, uuid.UUID] = {}
        self.statuses: dict[str, str] = {}
        symbol_id_map: dict[str, uuid.UUID] = {}
        for info in sorted(result.files, key=lambda i: i.relative_path):
            fid = uuid.uuid4()
            self.file_ids[info.relative_path] = fid
            frow = map_file_row(info, repo_id, fid, None)
            self.statuses[info.relative_path] = frow["parse_status"]
            rows["files"].append(frow)
            c = map_contents(info, repo_id, fid, symbol_id_map=symbol_id_map)
            rows["symbols"] += c.symbols
            rows["variables"] += c.variables
            rows["parameters"] += c.parameters
            rows["imports"] += [dict(r, import_id=uuid.uuid4()) for r in c.imports]
            rows["calls"] += [dict(r, call_id=uuid.uuid4()) for r in c.function_calls]
            rows["references"] += [dict(r, ref_id=uuid.uuid4()) for r in c.entity_references]
        self.rows = rows
        self.repo_id = repo_id
        langs = tuple(view_languages) if view_languages else tuple(sorted({f["language"] for f in rows["files"]}))
        self.view = LayerView.from_rows(repo_id, uuid.uuid4(), langs, **{k: v for k, v in rows.items()})
        self.results: dict = {}
        self._index: dict = {}

    # ------------------------------------------------------------------ resolution
    def resolve(self, resolver_cls, **kw):
        res = resolver_cls(self.view)
        out = res.resolve_references()
        self.results = out
        self._index = {}
        counts: dict = {}
        for rid, ref in sorted(self.view.references.items(), key=lambda kv: (self.view.path_of(kv[1].file_id),
                                                                           kv[1].line or 0, kv[1].kind, kv[1].name)):
            key = (self.view.path_of(ref.file_id), ref.kind, ref.name)
            n = counts[key] = counts.get(key, -1) + 1
            self._index[key + (n,)] = rid
        self.resolver = res
        return out

    def rid(self, path: str, kind: str, name: str, nth: int = 0) -> uuid.UUID:
        return self._index[(path, kind, name, nth)]

    def ref(self, path: str, kind: str, name: str, nth: int = 0):
        return self.results[self.rid(path, kind, name, nth)]

    def facts(self, path: str, kind: str, name: str, nth: int = 0):
        return self.view.references[self.rid(path, kind, name, nth)]

    # ------------------------------------------------------------------ describing targets
    def target(self, r):
        """('file', path) | ('symbol', path, qualified_name) | None"""
        if r.target_symbol_id is not None:
            s = self.view.symbols[r.target_symbol_id]
            return ("symbol", self.view.path_of(s.file_id), s.qualified_name)
        if r.target_file_id is not None:
            return ("file", self.view.path_of(r.target_file_id))
        return None

    def candidates(self, r):
        out = []
        for c in r.candidates:
            if c.symbol_id is not None:
                s = self.view.symbols[c.symbol_id]
                out.append((self.view.path_of(s.file_id), s.qualified_name))
            else:
                out.append((self.view.path_of(c.file_id),))
        return sorted(out)

    def symbols(self, path: str):
        return [s for s in self.view.symbols.values() if self.view.path_of(s.file_id) == path]

    def refs_of(self, path: str, kind: Optional[str] = None):
        return [(r, self.results.get(rid)) for rid, r in self.view.references.items()
                if self.view.path_of(r.file_id) == path and (kind is None or r.kind == kind)]

    # ------------------------------------------------------------------ a layer with context files (the loader's shape)
    def layer(self, own: Iterable[str], context: Iterable[str] = (), *, with_calls: bool = True) -> LayerView:
        """A view like the database loader builds it: files of `own` languages are resolved; files of `context` languages are read-only context
        (their declarations are loaded, their calls are not)."""
        own, context = set(own), set(context)
        r = self.rows
        in_own = {f["file_id"] for f in r["files"] if f["language"] in own}
        in_ctx = {f["file_id"] for f in r["files"] if f["language"] in context}
        reach = in_own | in_ctx
        return LayerView.from_rows(
            self.repo_id, uuid.uuid4(), tuple(sorted(own)),
            files=[f for f in r["files"] if f["file_id"] in in_own], context_files=[f for f in r["files"] if f["file_id"] in in_ctx],
            symbols=[x for x in r["symbols"] if x["file_id"] in reach], variables=[x for x in r["variables"] if x["file_id"] in reach],
            imports=[x for x in r["imports"] if x["file_id"] in reach],
            calls=[x for x in r["calls"] if x["source_file_id"] in in_own] if with_calls else [],
            parameters=[x for x in r["parameters"] if x["symbol_id"] in {y["symbol_id"] for y in r["symbols"] if y["file_id"] in reach}],
            references=[x for x in r["references"] if x["file_id"] in in_own])
