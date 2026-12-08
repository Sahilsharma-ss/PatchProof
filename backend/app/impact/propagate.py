"""
Impact propagation: a pure function of a dependency graph and a set of seeds (docs/23, section 6). No database here.

Nodes are symbols ("S", id) or files ("F", id): module-level code and imports belong to a file, not a symbol.
For every (node, channel) there is a state in the lattice NONE < UNCERTAIN < IMPACTED. A seed raises its own state;
every node that DEPENDS on a raised node (an `Edge` of `graph.dependents(node)`) is raised by the transfer function
`transfer`, which is monotone, so the result is the least fixpoint and does not depend on visit order. The breadth-first
traversal below and the plain worklist in `propagate_worklist` (used by the tests as an independent oracle) therefore
agree on every state; the traversal is breadth-first so that recorded distances are shortest paths.

Soundness stance (correction 9): propagation stops only where a rule of `Rules` allows it (today: the contract re-exposure
rule) or where the edge set is empty, and each rule can be switched off for testing. Anything not proven independent continues, as UNCERTAIN when the evidence is weak.
Budgets never drop impact silently: a node whose dependents were not expanded is marked `truncated`.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Iterable, Protocol

Node = tuple[str, str]                      # ("S", symbol_id) | ("F", file_id)
CONTRACT, BEHAVIOR = "CONTRACT", "BEHAVIOR"
CHANNELS = (CONTRACT, BEHAVIOR)


class State(IntEnum):
    NONE = 0
    UNCERTAIN = 1
    IMPACTED = 2


# Edge kinds whose dependent is a subtype or an overrider: a contract change always reaches it.
HIERARCHY_KINDS = frozenset({"INHERITS", "IMPLEMENTS", "OVERRIDES"})
# Edge kinds that mean "uses by name or through an import": the dependent's own signature decides whether the contract
# is re-exposed, and a name-only match is never certain.
USAGE_KINDS = frozenset({"CALL", "REFERENCE", "IMPORT", "NAME_MATCH", "DISPATCH", "STYLES", "TESTS", "OTHER"})


@dataclass(frozen=True)
class Edge:
    """`source` depends on the node this edge was listed for."""
    source: Node
    kind: str
    certain: bool = True
    reason: str = ""


@dataclass(frozen=True)
class NodeMeta:
    incomplete: bool = False                # its file is PARTIAL / FAILED: its facts may be missing
    typed: bool = False                     # statically typed language (the contract-stop rule is only sound there)
    mentions: frozenset[str] = frozenset()  # names appearing in its own signature / return type / parameters


class Graph(Protocol):
    def dependents(self, node: Node) -> Iterable[Edge]: ...
    def meta(self, node: Node) -> NodeMeta: ...


@dataclass(frozen=True)
class Rules:
    """The three stop rules. Turning one off must never lose impact, only add UNCERTAIN/extra nodes (tested)."""
    contract_reexposure: bool = True        # CONTRACT passes a typed user only if its own signature mentions the name


@dataclass(frozen=True)
class Budgets:
    max_nodes: int = 50_000
    max_distance: int = 60


@dataclass(frozen=True)
class Seed:
    node: Node
    channel: str
    state: State = State.IMPACTED
    reason: str = "changed"
    name: str = ""                           # simple name of the changed symbol (for the re-exposure rule)


@dataclass
class Impact:
    state: State
    reason: str
    via: str                                 # edge kind that last raised the state ("SEED" for seeds)
    origin: Node | None                      # the node whose impact raised this one
    distance: int
    name: str = ""                           # the changed name that reached here (carried for the re-exposure rule)
    truncated: bool = False


@dataclass
class Result:
    # keyed (node, channel, name): `name` is the changed simple name for the CONTRACT channel (the re-exposure rule needs it)
    # and "" for BEHAVIOR, so the state of a key never depends on which path reached it first.
    impacts: dict[tuple[Node, str, str], Impact] = field(default_factory=dict)
    truncated: bool = False

    def states(self) -> dict[tuple[Node, str], State]:
        """Per (node, channel): the highest state over all names."""
        out: dict[tuple[Node, str], State] = {}
        for (n, c, _), v in self.impacts.items():
            if v.state > out.get((n, c), State.NONE):
                out[(n, c)] = v.state
        return out

    def best(self) -> dict[tuple[Node, str], Impact]:
        """Per (node, channel): the strongest Impact (ties: lowest distance, then reason, for determinism)."""
        out: dict[tuple[Node, str], Impact] = {}
        for (n, c, _), v in sorted(self.impacts.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
            cur = out.get((n, c))
            if cur is None or (v.state, -v.distance) > (cur.state, -cur.distance):
                out[(n, c)] = v
        return out

    def nodes(self, channel: str | None = None, at_least: State = State.UNCERTAIN) -> set[Node]:
        return {n for (n, c), s in self.states().items() if (channel is None or c == channel) and s >= at_least}


def _cap(state: State, edge: Edge, meta: NodeMeta) -> State:
    if not edge.certain or meta.incomplete:
        return min(state, State.UNCERTAIN)
    return state


def transfer(edge: Edge, channel: str, state: State, name: str, meta: NodeMeta, rules: Rules) -> list[tuple[str, State]]:
    """What a dependent receives over `edge` when the node it depends on holds `state` on `channel`. Monotone in `state`."""
    if state is State.NONE:
        return []
    behavior = min(state, State.UNCERTAIN) if edge.kind == "IMPORT" else _cap(state, edge, meta)
    if channel == BEHAVIOR:
        return [(BEHAVIOR, behavior)]
    # CONTRACT: the dependent's behaviour can change (a broken call, a different override), and the contract itself may
    # travel on through the dependent's own signature or hierarchy position.
    out = [(BEHAVIOR, behavior)]
    if edge.kind in HIERARCHY_KINDS:
        out.append((CONTRACT, _cap(state, edge, meta)))
    elif rules.contract_reexposure and meta.typed:
        if name and name in meta.mentions:                         # re-exposed: it travels on
            out.append((CONTRACT, _cap(state, edge, meta)))
        # typed and not re-exposed: the contract does not travel further (stop rule 2)
    else:                                                          # untyped, or the rule is off: cannot prove it stops
        out.append((CONTRACT, _cap(state, edge, meta) if not rules.contract_reexposure else min(state, State.UNCERTAIN)))
    return out


def _key(node: Node, channel: str, name: str) -> tuple[Node, str, str]:
    return (node, channel, name if channel == CONTRACT else "")


def propagate(graph: Graph, seeds: Iterable[Seed], *, rules: Rules = Rules(), budgets: Budgets = Budgets()) -> Result:
    """
    Breadth-first traversal (a heap ordered by distance): a key is revisited only when its state strictly rises, and the
    distance recorded for a state is the shortest path that reaches it, so a distance budget truncates by real distance and
    not by the accident of a depth-first order. The fixpoint is the same as any other visit order (see the oracle).
    """
    res = Result()
    heap: list = []
    seq = 0
    for s in sorted(seeds, key=lambda s: (s.node, s.channel, s.name)):
        heapq.heappush(heap, (0, seq, s.node, s.channel, s.name, s.state, s.reason, "SEED", None))
        seq += 1
    while heap:
        dist, _, node, channel, name, state, reason, via, origin = heapq.heappop(heap)
        key = _key(node, channel, name)
        cur = res.impacts.get(key)
        if cur is not None and state <= cur.state:
            continue
        res.impacts[key] = imp = Impact(state, reason, via, origin, dist, key[2])
        if dist >= budgets.max_distance or len(res.impacts) > budgets.max_nodes:
            imp.truncated = True
            res.truncated = True
            continue
        for e in sorted(graph.dependents(node), key=lambda e: (e.kind, e.source, e.reason)):
            meta = graph.meta(e.source)
            for ch2, st2 in transfer(e, channel, state, key[2], meta, rules):
                if st2 is not State.NONE:
                    heapq.heappush(heap, (dist + 1, seq, e.source, ch2, key[2], st2,
                                          e.reason or f"{e.kind} of {node[1]}", e.kind, node))
                    seq += 1
    return res


def propagate_worklist(graph: Graph, seeds: Iterable[Seed], *, rules: Rules = Rules()) -> dict[tuple[Node, str], State]:
    """The simplest possible fixpoint (no budgets): repeat until no state changes. The tests' independent oracle."""
    states: dict[tuple[Node, str, str], State] = {}
    work: list[tuple[Node, str, str]] = []
    for s in seeds:
        k = _key(s.node, s.channel, s.name)
        if s.state > states.get(k, State.NONE):
            states[k] = s.state
            work.append(k)
    while work:
        node, channel, name = work.pop(0)
        for e in graph.dependents(node):
            for ch2, st2 in transfer(e, channel, states[(node, channel, name)], name, graph.meta(e.source), rules):
                k2 = _key(e.source, ch2, name)
                if st2 > states.get(k2, State.NONE):
                    states[k2] = st2
                    work.append(k2)
    out: dict[tuple[Node, str], State] = {}
    for (n, c, _), st in states.items():
        if st > out.get((n, c), State.NONE):
            out[(n, c)] = st
    return out
