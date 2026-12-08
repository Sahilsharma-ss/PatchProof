"""
Dependency graph views (folder, file, symbol), built only from stored resolver results.

An edge A -> B means "A depends on B": A imports B, calls into B, inherits from B, or references an entity declared in B.
Only EXACT and INFERRED references whose BOTH ends are files of the scope's layer become edges. Unresolved, ambiguous and
external references never become edges (we do not know, or it is not in the repository, where they go); they are counted
on the node where they start.

    file level    every source file; edges are file -> file links, rolled up from the selected kinds
    folder level  the direct children (sub-folders and files) of one folder; each file link is rolled up to the children
                  that contain its two ends, links to or from outside the folder are counted on the child (outside_in/out)
    symbol level  functions, methods and classes around one focus symbol: call and inheritance edges. Calls made outside
                  any function are drawn from a "module" node of their file.

Edges are aggregated in SQL (one GROUP BY per kind) and traversed in Python, so a request costs a handful of statements
regardless of depth. Rows are bounded by GRAPH_EDGE_ROWS_MAX; when that bound is hit the result is marked truncated.
"""
from __future__ import annotations

import uuid
from collections import defaultdict, deque
from typing import Iterable, Optional

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from database.models.entity_reference import EntityReference
from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.relationship import Relationship
from database.models.symbol import Symbol

from .. import limits
from ..errors import InvalidArgument, NotFound
from ..graph_schemas import GraphEdge, GraphNode, GraphResult
from ..paths import normalize_dir_path, normalize_file_path
from ..scope import SnapshotScope, in_layer
from .symbols import parse_symbol_id

RESOLVED = ("EXACT", "INFERRED")
NOT_LINKED = ("UNRESOLVED", "AMBIGUOUS")
EDGE_KINDS = ("import", "call", "inherit", "reference")
FILE_DEFAULT_KINDS = EDGE_KINDS
SYMBOL_KINDS = ("call", "inherit")
MARKUP_PREFIXES = ("JSX_", "HTML_", "CSS_", "SQL_")      # elements, selectors, tables: not nodes of a code graph
INHERIT_TYPES = ("INHERITS", "OVERRIDES")
STYLE_TYPES = ("STYLES", "STYLES_JSX")                   # stored rule -> element; drawn element file -> stylesheet


# ------------------------------------------------------------------------------ parameters

def validate(level: str, depth, direction, kinds, max_nodes) -> tuple[int, str, tuple[str, ...], int]:
    if level not in ("folder", "file", "symbol"):
        raise InvalidArgument("level must be one of folder, file, symbol.")
    depth = 1 if depth is None else depth
    if isinstance(depth, bool) or not isinstance(depth, int) or not 1 <= depth <= limits.GRAPH_MAX_DEPTH:
        raise InvalidArgument(f"depth must be an integer from 1 to {limits.GRAPH_MAX_DEPTH}.")
    direction = direction or "both"
    if direction not in ("both", "in", "out"):
        raise InvalidArgument("direction must be one of both, in, out.")
    allowed = SYMBOL_KINDS if level == "symbol" else EDGE_KINDS
    if kinds is None or (isinstance(kinds, str) and kinds.strip() == ""):
        chosen = allowed
    else:
        names = [k.strip() for k in (kinds.split(",") if isinstance(kinds, str) else kinds) if k.strip()]
        bad = [k for k in names if k not in allowed]
        if bad:
            raise InvalidArgument(f"kinds for the {level} level must be among: {', '.join(allowed)}.")
        chosen = tuple(k for k in allowed if k in names)       # canonical order, no duplicates
    max_nodes = limits.GRAPH_DEFAULT_NODES if max_nodes is None else max_nodes
    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
        raise InvalidArgument("max_nodes must be a positive integer.")
    return depth, direction, chosen, min(max_nodes, limits.GRAPH_MAX_NODES)


# ------------------------------------------------------------------------------ shared helpers

def _code_symbol(col):
    return and_(*[~col.startswith(p) for p in MARKUP_PREFIXES])


class _Edges:
    """(source, target) -> per-kind and per-resolution counts."""

    def __init__(self):
        self.kinds: dict[tuple, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.res: dict[tuple, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.truncated = False

    def add(self, src, dst, kind: str, resolution: str, n: int) -> None:
        if src is None or dst is None or src == dst:
            return
        self.kinds[(src, dst)][kind] += n
        self.res[(src, dst)][resolution] += n

    def pairs(self):
        return self.kinds.keys()

    def adjacency(self):
        out, inc = defaultdict(set), defaultdict(set)
        for s, t in self.kinds:
            out[s].add(t)
            inc[t].add(s)
        return out, inc

    def to_models(self, keep: set, ident=lambda x: x) -> list[GraphEdge]:
        models = []
        for (s, t), kinds in self.kinds.items():
            if s in keep and t in keep:
                res = dict(self.res[(s, t)])
                models.append(GraphEdge(source=ident(s), target=ident(t), count=sum(kinds.values()), kinds=dict(kinds),
                                        resolution=res, confidence="INFERRED" if res.get("INFERRED") else "EXACT"))
        models.sort(key=lambda e: (e.source, e.target))
        return models


def _bounded(db: Session, q, edges: _Edges):
    rows = db.execute(q.limit(limits.GRAPH_EDGE_ROWS_MAX + 1)).all()
    if len(rows) > limits.GRAPH_EDGE_ROWS_MAX:
        edges.truncated = True
        rows = rows[: limits.GRAPH_EDGE_ROWS_MAX]
    return rows


def _two_files(scope: SnapshotScope):
    sf, tf = aliased(File), aliased(File)
    both = and_(sf.repo_id == scope.repo_id, tf.repo_id == scope.repo_id, in_layer(scope, sf), in_layer(scope, tf))
    return sf, tf, both


# ------------------------------------------------------------------------------ file -> file links

def file_edges(db: Session, scope: SnapshotScope, kinds: Iterable[str]) -> _Edges:
    """File-level links of the layer, keyed by file id."""
    edges = _Edges()
    r = scope.repo_id
    if "import" in kinds:
        sf, tf, both = _two_files(scope)
        q = (select(Import.file_id, Import.target_file_id, Import.resolution, func.count())
             .join(sf, sf.file_id == Import.file_id).join(tf, tf.file_id == Import.target_file_id)
             .where(Import.repo_id == r, Import.resolution.in_(RESOLVED), both)
             .group_by(Import.file_id, Import.target_file_id, Import.resolution))
        for s, t, res, n in _bounded(db, q, edges):
            edges.add(s, t, "import", res, n)
    if "call" in kinds:
        sf, tf, both = _two_files(scope)
        ts = aliased(Symbol)
        q = (select(FunctionCall.source_file_id, ts.file_id, FunctionCall.resolution, func.count())
             .join(sf, sf.file_id == FunctionCall.source_file_id)
             .join(ts, and_(ts.repo_id == r, ts.symbol_id == FunctionCall.target_symbol_id))
             .join(tf, tf.file_id == ts.file_id)
             .where(FunctionCall.repo_id == r, FunctionCall.resolution.in_(RESOLVED), both)
             .group_by(FunctionCall.source_file_id, ts.file_id, FunctionCall.resolution))
        for s, t, res, n in _bounded(db, q, edges):
            edges.add(s, t, "call", res, n)
    if "inherit" in kinds:
        for s, t, res, n in _relationship_file_rows(db, scope, INHERIT_TYPES, edges):
            edges.add(s, t, "inherit", res, n)
    if "reference" in kinds:
        sf, tf, both = _two_files(scope)
        ts = aliased(Symbol)
        target_file = func.coalesce(EntityReference.target_file_id, ts.file_id)
        q = (select(EntityReference.file_id, target_file, EntityReference.resolution, func.count())
             .join(sf, sf.file_id == EntityReference.file_id)
             .outerjoin(ts, and_(ts.repo_id == r, ts.symbol_id == EntityReference.target_symbol_id))
             .join(tf, tf.file_id == target_file)
             .where(EntityReference.repo_id == r, EntityReference.resolution.in_(RESOLVED), both)
             .group_by(EntityReference.file_id, target_file, EntityReference.resolution))
        for s, t, res, n in _bounded(db, q, edges):
            edges.add(s, t, "reference", res, n)
        for rule_file, element_file, res, n in _relationship_file_rows(db, scope, STYLE_TYPES, edges):
            edges.add(element_file, rule_file, "reference", res, n)          # the styled file depends on the stylesheet
    return edges


def _relationship_file_rows(db: Session, scope: SnapshotScope, types, edges: _Edges):
    a, b = aliased(Symbol), aliased(Symbol)
    sf, tf, both = _two_files(scope)
    q = (select(a.file_id, b.file_id, Relationship.resolution, func.count())
         .join(a, and_(a.repo_id == scope.repo_id, a.symbol_id == Relationship.source_symbol_id))
         .join(b, and_(b.repo_id == scope.repo_id, b.symbol_id == Relationship.target_symbol_id))
         .join(sf, sf.file_id == a.file_id).join(tf, tf.file_id == b.file_id)
         .where(Relationship.repo_id == scope.repo_id, Relationship.relationship_type.in_(types),
                Relationship.resolution.in_(RESOLVED), both)
         .group_by(a.file_id, b.file_id, Relationship.resolution))
    return _bounded(db, q, edges)


def _layer_files(db: Session, scope: SnapshotScope) -> dict[uuid.UUID, tuple[str, Optional[str]]]:
    return {fid: (p, lang) for fid, p, lang in db.execute(
        select(File.file_id, File.file_path, File.language)
        .where(File.repo_id == scope.repo_id, in_layer(scope, File)))}


def _per_file_counts(db: Session, scope: SnapshotScope, kinds) -> tuple[dict, dict, dict]:
    """file id -> code symbols, external references, not-linked references (for the selected kinds)."""
    r = scope.repo_id
    code = dict(db.execute(
        select(Symbol.file_id, func.count()).join(File, File.file_id == Symbol.file_id)
        .where(Symbol.repo_id == r, File.repo_id == r, in_layer(scope, File), _code_symbol(Symbol.symbol_type))
        .group_by(Symbol.file_id)).all())
    external: dict = defaultdict(int)
    unresolved: dict = defaultdict(int)
    sources = []
    if "import" in kinds:
        sources.append((Import, Import.file_id))
    if "call" in kinds:
        sources.append((FunctionCall, FunctionCall.source_file_id))
    if "reference" in kinds:
        sources.append((EntityReference, EntityReference.file_id))
    for model, file_col in sources:
        q = (select(file_col, model.resolution, func.count()).join(File, File.file_id == file_col)
             .where(model.repo_id == r, File.repo_id == r, in_layer(scope, File),
                    model.resolution.in_(("EXTERNAL",) + NOT_LINKED))
             .group_by(file_col, model.resolution))
        for fid, res, n in db.execute(q):
            (external if res == "EXTERNAL" else unresolved)[fid] += n
    return code, external, unresolved


def _bfs(focus, out_adj, in_adj, depth: int, direction: str) -> dict:
    """node -> distance, breadth first, following edges forward (out), backward (in) or both."""
    dist = {focus: 0}
    queue = deque([focus])
    while queue:
        node = queue.popleft()
        if dist[node] >= depth:
            continue
        nxt = set()
        if direction in ("both", "out"):
            nxt |= out_adj.get(node, set())
        if direction in ("both", "in"):
            nxt |= in_adj.get(node, set())
        for n in nxt:
            if n not in dist:
                dist[n] = dist[node] + 1
                queue.append(n)
    return dist


def _file_label(path: str) -> str:
    return path.rsplit("/", 1)[-1]


# ------------------------------------------------------------------------------ file level

def file_graph(db: Session, scope: SnapshotScope, focus: Optional[str], depth: int, direction: str,
               kinds: tuple[str, ...], max_nodes: int) -> GraphResult:
    files = _layer_files(db, scope)
    by_path = {p: fid for fid, (p, _) in files.items()}
    edges = file_edges(db, scope, kinds)
    out_adj, in_adj = edges.adjacency()
    code, external, unresolved = _per_file_counts(db, scope, kinds)

    if focus is not None:
        path = normalize_file_path(focus)
        if path not in by_path:
            raise NotFound("File not found.")
        dist = _bfs(by_path[path], out_adj, in_adj, depth, direction)
        ordered = sorted(dist, key=lambda f: (dist[f], files[f][0]))
    else:
        path = None
        dist = {}
        linked = set(out_adj) | set(in_adj)
        # source files plus anything that takes part in a link; assets (images, fonts) with no link are left out
        candidates = [f for f, (_, lang) in files.items() if lang not in (None, "asset") or f in linked]
        degree = {f: len(out_adj.get(f, ())) + len(in_adj.get(f, ())) for f in candidates}
        ordered = sorted(candidates, key=lambda f: (-degree[f], files[f][0]))

    keep = ordered[:max_nodes]
    keep_set = set(keep)
    nodes = []
    for f in sorted(keep, key=lambda x: files[x][0]):
        p, lang = files[f]
        nodes.append(GraphNode(id=p, kind="file", label=_file_label(p), path=p, language=lang,
                               code_symbols=code.get(f, 0), distance=dist.get(f), focus=(p == path),
                               external_refs=external.get(f, 0), unresolved_refs=unresolved.get(f, 0)))
    return GraphResult(level="file", focus=path, depth=depth if path else None, direction=direction, kinds=list(kinds),
                       nodes=nodes, edges=edges.to_models(keep_set, ident=lambda fid: files[fid][0]),
                       truncated=edges.truncated or len(ordered) > len(keep), total_nodes=len(ordered),
                       max_nodes=max_nodes)


# ------------------------------------------------------------------------------ folder level

def folder_graph(db: Session, scope: SnapshotScope, focus: Optional[str], kinds: tuple[str, ...],
                 max_nodes: int) -> GraphResult:
    prefix = normalize_dir_path(focus)
    files = _layer_files(db, scope)
    under = {fid: p for fid, (p, _) in files.items() if prefix == "" or p.startswith(prefix + "/")}
    if prefix and not under:
        raise NotFound("Folder not found.")
    cut = len(prefix) + 1 if prefix else 0

    def child_of(fid) -> Optional[str]:
        p = under.get(fid)
        if p is None:
            return None
        head, sep, _ = p[cut:].partition("/")
        return (prefix + "/" + head if prefix else head) if sep else p

    code, external, unresolved = _per_file_counts(db, scope, kinds)
    info: dict[str, dict] = {}
    for fid, p in under.items():
        c = child_of(fid)
        is_folder = c != p
        d = info.setdefault(c, {"folder": is_folder, "files": 0, "code": 0, "ext": 0, "unres": 0,
                                "lang": None if is_folder else files[fid][1], "in": 0, "out": 0})
        d["files"] += 1
        d["code"] += code.get(fid, 0)
        d["ext"] += external.get(fid, 0)
        d["unres"] += unresolved.get(fid, 0)

    raw = file_edges(db, scope, kinds)
    rolled = _Edges()
    rolled.truncated = raw.truncated
    for (s, t), per_kind in raw.kinds.items():
        cs, ct = child_of(s), child_of(t)
        n = sum(per_kind.values())
        if cs is None and ct is None:
            continue
        if cs is None:
            info[ct]["in"] += n
            continue
        if ct is None:
            info[cs]["out"] += n
            continue
        if cs == ct:
            continue                                   # both ends inside the same child: not drawn at this level
        for kind, k in per_kind.items():
            rolled.kinds[(cs, ct)][kind] += k
        for res, k in raw.res[(s, t)].items():
            rolled.res[(cs, ct)][res] += k

    ordered = sorted(info, key=lambda c: (not info[c]["folder"], c.lower()))
    keep = ordered[:max_nodes]
    nodes = [GraphNode(id=c, kind="folder" if info[c]["folder"] else "file", label=_file_label(c), path=c,
                       language=info[c]["lang"], file_count=info[c]["files"] if info[c]["folder"] else None,
                       code_symbols=info[c]["code"], has_children=info[c]["folder"], external_refs=info[c]["ext"],
                       unresolved_refs=info[c]["unres"], outside_in=info[c]["in"], outside_out=info[c]["out"])
             for c in keep]
    return GraphResult(level="folder", focus=prefix, direction="both", kinds=list(kinds), nodes=nodes,
                       edges=rolled.to_models(set(keep)), truncated=rolled.truncated or len(ordered) > len(keep),
                       total_nodes=len(ordered), max_nodes=max_nodes)


# ------------------------------------------------------------------------------ symbol level

def _module_id(path: str) -> str:
    return "module:" + path


def symbol_graph(db: Session, scope: SnapshotScope, focus: Optional[str], depth: int, direction: str,
                 kinds: tuple[str, ...], max_nodes: int) -> GraphResult:
    if focus is None:
        raise InvalidArgument("the symbol level needs a focus symbol id.")
    focus_id = parse_symbol_id(focus)
    r = scope.repo_id
    files = _layer_files(db, scope)
    found = db.scalar(select(Symbol.symbol_id).join(File, File.file_id == Symbol.file_id)
                      .where(Symbol.repo_id == r, Symbol.symbol_id == focus_id, File.repo_id == r, in_layer(scope, File)))
    if found is None:
        raise NotFound("Symbol not found.")

    edges = _Edges()
    if "call" in kinds:
        sf, tf, both = _two_files(scope)
        ts = aliased(Symbol)
        # a call made outside any function starts at its file's module node (keyed by file id here)
        source = func.coalesce(FunctionCall.source_symbol_id, FunctionCall.source_file_id)
        q = (select(source, FunctionCall.source_symbol_id.is_(None), FunctionCall.target_symbol_id,
                    FunctionCall.resolution, func.count())
             .join(sf, sf.file_id == FunctionCall.source_file_id)
             .join(ts, and_(ts.repo_id == r, ts.symbol_id == FunctionCall.target_symbol_id))
             .join(tf, tf.file_id == ts.file_id)
             .where(FunctionCall.repo_id == r, FunctionCall.resolution.in_(RESOLVED), both)
             .group_by(source, FunctionCall.source_symbol_id.is_(None), FunctionCall.target_symbol_id,
                       FunctionCall.resolution))
        for s, is_module, t, res, n in _bounded(db, q, edges):
            edges.add(("m", s) if is_module else s, t, "call", res, n)
    if "inherit" in kinds:
        a, b = aliased(Symbol), aliased(Symbol)
        sf, tf, both = _two_files(scope)
        q = (select(Relationship.source_symbol_id, Relationship.target_symbol_id, Relationship.resolution, func.count())
             .join(a, and_(a.repo_id == r, a.symbol_id == Relationship.source_symbol_id))
             .join(b, and_(b.repo_id == r, b.symbol_id == Relationship.target_symbol_id))
             .join(sf, sf.file_id == a.file_id).join(tf, tf.file_id == b.file_id)
             .where(Relationship.repo_id == r, Relationship.relationship_type.in_(INHERIT_TYPES),
                    Relationship.resolution.in_(RESOLVED), both)
             .group_by(Relationship.source_symbol_id, Relationship.target_symbol_id, Relationship.resolution))
        for s, t, res, n in _bounded(db, q, edges):
            edges.add(s, t, "inherit", res, n)

    out_adj, in_adj = edges.adjacency()
    dist = _bfs(focus_id, out_adj, in_adj, depth, direction)
    ordered = sorted(dist, key=lambda x: (dist[x], str(x)))
    keep = ordered[:max_nodes]
    keep_set = set(keep)

    sym_ids = [x for x in keep if not isinstance(x, tuple)]
    syms = {row.symbol_id: row for row in db.execute(
        select(Symbol.symbol_id, Symbol.symbol_name, Symbol.qualified_name, Symbol.symbol_type, Symbol.start_line,
               Symbol.file_id).where(Symbol.repo_id == r, Symbol.symbol_id.in_(sym_ids)))} if sym_ids else {}
    ext, unres = _per_symbol_counts(db, scope, sym_ids) if "call" in kinds else ({}, {})

    def ident(x) -> str:
        return _module_id(files[x[1]][0]) if isinstance(x, tuple) else str(x)

    nodes = []
    for x in keep:
        if isinstance(x, tuple):
            p, lang = files[x[1]]
            nodes.append(GraphNode(id=_module_id(p), kind="module", label=f"{_file_label(p)} (module)", path=p,
                                   language=lang, distance=dist[x]))
            continue
        s = syms.get(x)
        if s is None:
            continue
        p, lang = files.get(s.file_id, ("", None))
        nodes.append(GraphNode(id=str(x), kind="symbol", label=s.symbol_name, path=p, language=lang,
                               symbol_type=s.symbol_type, qualified_name=s.qualified_name, start_line=s.start_line,
                               distance=dist[x], focus=(x == focus_id), external_refs=ext.get(x, 0),
                               unresolved_refs=unres.get(x, 0)))
    nodes.sort(key=lambda n: (n.distance or 0, n.path, n.start_line or 0, n.id))
    return GraphResult(level="symbol", focus=str(focus_id), depth=depth, direction=direction, kinds=list(kinds),
                       nodes=nodes, edges=edges.to_models(keep_set, ident=ident),
                       truncated=edges.truncated or len(ordered) > len(keep), total_nodes=len(ordered),
                       max_nodes=max_nodes)


def _per_symbol_counts(db: Session, scope: SnapshotScope, sym_ids) -> tuple[dict, dict]:
    if not sym_ids:
        return {}, {}
    ext: dict = defaultdict(int)
    unres: dict = defaultdict(int)
    q = (select(FunctionCall.source_symbol_id, FunctionCall.resolution, func.count())
         .join(File, File.file_id == FunctionCall.source_file_id)
         .where(FunctionCall.repo_id == scope.repo_id, File.repo_id == scope.repo_id, in_layer(scope, File),
                FunctionCall.source_symbol_id.in_(sym_ids), FunctionCall.resolution.in_(("EXTERNAL",) + NOT_LINKED))
         .group_by(FunctionCall.source_symbol_id, FunctionCall.resolution))
    for sid, res, n in db.execute(q):
        (ext if res == "EXTERNAL" else unres)[sid] += n
    return ext, unres
