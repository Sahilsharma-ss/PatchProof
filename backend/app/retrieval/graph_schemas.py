"""
Response models of the dependency graph (GET /graph). Every edge is built from STORED resolver results (EXACT or INFERRED
with a target inside the same snapshot); nothing is matched by name. Unresolved and external references are never edges:
they are reported as counts on the node they start from, so the graph does not pretend to know where they go.
"""
from __future__ import annotations

from typing import Literal, Optional

from .schemas import _Model

GraphLevel = Literal["folder", "file", "symbol"]
EdgeKind = Literal["import", "call", "inherit", "reference"]


class GraphNode(_Model):
    id: str                                         # folder/file: its path ("" is the repository root); symbol: symbol id
    kind: Literal["folder", "file", "symbol", "module"]   # module: module-level code of a file (calls outside any function)
    label: str                                      # short name to draw
    path: str                                       # folder/file path; for symbols, the file that declares them
    language: Optional[str] = None
    symbol_type: Optional[str] = None               # symbols only (FUNCTION, METHOD, CLASS ...)
    qualified_name: Optional[str] = None
    start_line: Optional[int] = None
    file_count: Optional[int] = None                # folders only
    code_symbols: Optional[int] = None              # functions/classes/methods etc. declared (markup elements excluded)
    has_children: bool = False                      # folder: can be expanded
    distance: Optional[int] = None                  # hops from the focus node (null when there is no focus)
    focus: bool = False
    external_refs: int = 0                          # references leaving the repository (libraries, stdlib)
    unresolved_refs: int = 0                        # references the resolver could not link
    outside_in: int = 0                             # folder view: links arriving from outside the shown folder
    outside_out: int = 0                            # folder view: links leaving the shown folder


class GraphEdge(_Model):
    source: str                                     # node id of the dependent (the side that imports / calls / inherits)
    target: str                                     # node id of what it depends on
    count: int                                      # underlying references rolled into this edge
    kinds: dict[str, int]                           # import / call / inherit / reference -> count
    resolution: dict[str, int]                      # EXACT / INFERRED -> count
    confidence: Literal["EXACT", "INFERRED"]        # the weakest of the references behind the edge


class GraphResult(_Model):
    level: GraphLevel
    focus: Optional[str] = None                     # the folder path, file path or symbol id the view is centred on
    depth: Optional[int] = None
    direction: Literal["both", "in", "out"] = "both"
    kinds: list[str]
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = False                         # True when nodes were left out to stay within max_nodes
    total_nodes: int                                # nodes that matched before the cap
    max_nodes: int
    basis: Literal["RESOLVED"] = "RESOLVED"
