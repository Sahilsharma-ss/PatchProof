"""
The dependency graph of one snapshot layer, loaded in a handful of bulk SELECTs (no per-node queries) and served to
`propagate`. It reads through `effective_files(snapshot_id)`, so a MAIN snapshot and (in S6) a PR layer use the same code.

Edges (docs/23, 6.1), always expressed as "who depends on this node":
  * resolved calls, imports and entity references (target symbol -> the symbol or file that holds the reference);
  * AMBIGUOUS references: every stored candidate is a possible target (uncertain);
  * references that did not link (UNRESOLVED, EXTERNAL, PENDING, ...) and whose NAME equals the changed symbol's name
    (uncertain: a new or changed symbol with that name might now be what they mean);
  * hierarchy: base -> derived (INHERITS, IMPLEMENTS), overridden -> overrider (OVERRIDES), and overrider -> the callers
    of the overridden method (dynamic dispatch, uncertain);
  * file imports: an importer depends on the file it imports (module-level code runs at import time).
A reference with no enclosing symbol (module-level code) belongs to its FILE node ("F"). An import gives ("U", file):
"this file may use the changed symbol somewhere". It is reported but terminal: it has no dependents, because a file that
merely MAY use a symbol is not a file whose own top-level behaviour changed (that is what an "F" node means, and only
"F" nodes reach the symbols defined in the file and the files that import it).
"""
from __future__ import annotations

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from .propagate import Edge, Node, NodeMeta

TYPED_LANGUAGES = frozenset({"java", "typescript"})
LINKED = ("EXACT", "INFERRED")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# relationship_type -> (dependent side, kind). "source" means the relationship's source depends on its target.
_REL = {"INHERITS": ("source", "INHERITS"), "IMPLEMENTS": ("source", "IMPLEMENTS"), "OVERRIDES": ("source", "OVERRIDES"),
        "TESTS": ("source", "TESTS"), "REFERENCES": ("source", "REFERENCE"), "EXPORTS": ("source", "OTHER"),
        "STYLES": ("target", "STYLES"), "STYLES_JSX": ("target", "STYLES")}


def simple_name(name: str | None) -> str:
    """The last segment of a dotted / scoped name: `a.b.c` -> `c`, `Foo::bar` -> `bar`, `pkg/mod` -> `mod`."""
    if not name:
        return ""
    return re.split(r"[./:#\\]+", name.strip().rstrip("()"))[-1].strip()


@dataclass
class SymbolInfo:
    symbol_id: uuid.UUID
    file_id: uuid.UUID
    file_path: str
    name: str
    qualified_name: str
    symbol_type: str
    start_line: int | None


class DbGraph:
    def __init__(self, db: Session, repo_id: uuid.UUID, snapshot_id: uuid.UUID):
        self.repo_id, self.snapshot_id = repo_id, snapshot_id
        p = {"r": repo_id, "s": snapshot_id}
        q = lambda sql: db.execute(text(sql), p).all()          # noqa: E731
        layer = "WITH layer AS MATERIALIZED (SELECT file_id, file_path, language, parse_status FROM effective_files(:s)) "

        self.files = {r.file_id: r for r in q(layer + "SELECT file_id, file_path, language, parse_status FROM layer")}
        self.path_to_file = {r.file_path: fid for fid, r in self.files.items()}
        self.symbols: dict[uuid.UUID, SymbolInfo] = {}
        mentions: dict[uuid.UUID, set[str]] = defaultdict(set)
        for r in q(layer + """SELECT y.symbol_id, y.file_id, y.symbol_name, y.qualified_name, y.symbol_type, y.start_line,
                                     y.signature, y.return_type FROM symbols y JOIN layer l ON l.file_id = y.file_id
                              WHERE y.repo_id = :r"""):
            self.symbols[r.symbol_id] = SymbolInfo(r.symbol_id, r.file_id, self.files[r.file_id].file_path, r.symbol_name,
                                                   r.qualified_name, r.symbol_type, r.start_line)
            mentions[r.symbol_id].update(_WORD.findall(f"{r.signature or ''} {r.return_type or ''}"))
        for r in q(layer + """SELECT a.symbol_id, a.parameter_type FROM parameters a JOIN symbols y ON y.symbol_id = a.symbol_id
                              JOIN layer l ON l.file_id = y.file_id WHERE a.repo_id = :r AND a.parameter_type IS NOT NULL"""):
            mentions[r.symbol_id].update(_WORD.findall(r.parameter_type))
        self._mentions = mentions

        self._dep: dict[Node, list[Edge]] = defaultdict(list)          # target node -> dependents
        self._unlinked: dict[str, list[Edge]] = defaultdict(list)       # simple name -> uncertain dependents
        self._candidates: dict[tuple[str, uuid.UUID], list[uuid.UUID]] = defaultdict(list)
        for r in q("SELECT call_id, import_id, ref_id, candidate_symbol_id FROM reference_candidates WHERE repo_id = :r"):
            for kind, rid in (("C", r.call_id), ("I", r.import_id), ("R", r.ref_id)):
                if rid is not None and r.candidate_symbol_id is not None:
                    self._candidates[(kind, rid)].append(r.candidate_symbol_id)

        def holder(symbol_id, file_id) -> Node:
            return ("S", str(symbol_id)) if symbol_id is not None else ("F", str(file_id))

        for r in q(layer + """SELECT c.call_id, c.source_file_id, c.source_symbol_id, c.called_name, c.target_symbol_id, c.resolution,
                                     c.receiver
                              FROM function_calls c JOIN layer l ON l.file_id = c.source_file_id WHERE c.repo_id = :r"""):
            self._reference("C", r.call_id, holder(r.source_symbol_id, r.source_file_id), r.called_name, r.target_symbol_id,
                            None, r.resolution, "CALL", qualified=bool(r.receiver))
        for r in q(layer + """SELECT i.import_id, i.file_id, i.module_name, i.imported_name, i.target_symbol_id,
                                     i.target_file_id, i.resolution
                              FROM imports i JOIN layer l ON l.file_id = i.file_id WHERE i.repo_id = :r"""):
            self._reference("I", r.import_id, ("U", str(r.file_id)), r.imported_name or r.module_name, r.target_symbol_id,
                            r.target_file_id, r.resolution, "IMPORT", also=(r.module_name,))
        for r in q(layer + """SELECT e.ref_id, e.file_id, e.source_symbol_id, e.ref_name, e.target_symbol_id, e.target_file_id,
                                     e.resolution, e.is_dynamic
                              FROM entity_references e JOIN layer l ON l.file_id = e.file_id WHERE e.repo_id = :r"""):
            self._reference("R", r.ref_id, holder(r.source_symbol_id, r.file_id), r.ref_name, r.target_symbol_id,
                            r.target_file_id, r.resolution, "REFERENCE", dynamic=bool(r.is_dynamic))

        for r in q(layer + """SELECT x.source_symbol_id, x.target_symbol_id, x.relationship_type, x.resolution
                              FROM relationships x JOIN symbols y ON y.symbol_id = x.source_symbol_id
                              JOIN layer l ON l.file_id = y.file_id WHERE x.repo_id = :r"""):
            if r.target_symbol_id is None or r.source_symbol_id is None:
                continue
            side, kind = _REL.get(r.relationship_type, ("both", "OTHER"))
            s, t = ("S", str(r.source_symbol_id)), ("S", str(r.target_symbol_id))
            certain = r.resolution in LINKED
            if side in ("source", "both"):
                self._dep[t].append(Edge(s, kind, certain, f"{r.relationship_type} {t[1]}"))
            if side in ("target", "both"):
                self._dep[s].append(Edge(t, kind, certain, f"{r.relationship_type} {s[1]}"))
        # dynamic dispatch: whoever calls the overridden method may reach the overrider
        for r in q(layer + """SELECT x.source_symbol_id, x.target_symbol_id FROM relationships x
                              JOIN symbols y ON y.symbol_id = x.source_symbol_id JOIN layer l ON l.file_id = y.file_id
                              WHERE x.repo_id = :r AND x.relationship_type = 'OVERRIDES'
                                AND x.source_symbol_id IS NOT NULL AND x.target_symbol_id IS NOT NULL"""):
            over, base = ("S", str(r.source_symbol_id)), ("S", str(r.target_symbol_id))
            for e in list(self._dep.get(base, ())):
                if e.kind in ("CALL", "REFERENCE"):
                    self._dep[over].append(Edge(e.source, "DISPATCH", False, f"may dispatch to override {over[1]}"))
        # the symbols of a file depend on the file's own top-level code and imports (a changed module-level value or an
        # import that now resolves differently can change what they do): uncertain, because it cannot be proven either way
        for sym in self.symbols.values():
            self._dep[("F", str(sym.file_id))].append(Edge(("S", str(sym.symbol_id)), "FILE_CONTENT", False,
                                                           "defined in a file whose top-level code or imports changed"))
        # a file is depended on by the files that import it
        for r in q(layer + """SELECT i.file_id, i.target_file_id FROM imports i JOIN layer l ON l.file_id = i.file_id
                              WHERE i.repo_id = :r AND i.target_file_id IS NOT NULL"""):
            self._dep[("F", str(r.target_file_id))].append(Edge(("F", str(r.file_id)), "FILE_IMPORT", True, "imports the file"))

    def _reference(self, kind: str, rid, holder: Node, name, target_symbol, target_file, resolution, edge_kind,
                   dynamic: bool = False, qualified: bool = False, also: tuple = ()) -> None:
        if resolution in LINKED and target_symbol is not None:
            self._dep[("S", str(target_symbol))].append(Edge(holder, edge_kind, not dynamic, f"{edge_kind.lower()} resolved"))
            return
        if resolution in LINKED and target_file is not None:        # a link to a file (import of a module)
            self._dep[("F", str(target_file))].append(Edge(holder, edge_kind, not dynamic, f"{edge_kind.lower()} of module"))
            return
        for cand in self._candidates.get((kind, rid), ()):
            self._dep[("S", str(cand))].append(Edge(holder, edge_kind, False, f"{edge_kind.lower()} candidate"))
        # An EXTERNAL call through a receiver (`obj.get()`) was decided from the receiver, not from the name: an internal
        # symbol of the same name cannot change it. A bare external name (`print()`) can still be shadowed, so it matches.
        if resolution == "EXTERNAL" and qualified:
            return
        for n in {simple_name(x) for x in (name, *also)} - {""}:
            self._unlinked[n].append(Edge(holder, "NAME_MATCH", False, f"{resolution.lower()} {edge_kind.lower()} of '{n}'"))

    # ---- Graph protocol -------------------------------------------------------------------------------------------
    def dependents(self, node: Node) -> list[Edge]:
        if node[0] == "N":                                           # a name that appeared (a new symbol or file)
            return list(self._unlinked.get(node[1], ()))
        out = list(self._dep.get(node, ()))
        if node[0] == "S":
            info = self.symbols.get(uuid.UUID(node[1]))
            if info is not None:
                out.extend(e for e in self._unlinked.get(info.name, ()) if e.source != node)
        return out

    def meta(self, node: Node) -> NodeMeta:
        if node[0] in ("F", "U"):
            f = self.files.get(uuid.UUID(node[1]))
            return NodeMeta(incomplete=bool(f and f.parse_status not in ("PARSED",)),
                            typed=bool(f and f.language in TYPED_LANGUAGES))
        sym = self.symbols.get(uuid.UUID(node[1]))
        if sym is None:
            return NodeMeta(incomplete=True)
        f = self.files[sym.file_id]
        return NodeMeta(incomplete=f.parse_status not in ("PARSED",), typed=f.language in TYPED_LANGUAGES,
                        mentions=frozenset(self._mentions.get(sym.symbol_id, ())))

    def describe(self, node: Node) -> dict:
        if node[0] == "N":
            return dict(node_kind="SYMBOL", symbol_id=None, file_path=None, qualified_name=node[1], symbol_type=None,
                        start_line=None)
        if node[0] in ("F", "U"):
            f = self.files.get(uuid.UUID(node[1]))
            return dict(node_kind="FILE", symbol_id=None, file_path=f.file_path if f else None, qualified_name=None,
                        symbol_type=None, start_line=None)
        s = self.symbols.get(uuid.UUID(node[1]))
        return dict(node_kind="SYMBOL", symbol_id=uuid.UUID(node[1]), file_path=s.file_path if s else None,
                    qualified_name=s.qualified_name if s else None, symbol_type=s.symbol_type if s else None,
                    start_line=s.start_line if s else None)
