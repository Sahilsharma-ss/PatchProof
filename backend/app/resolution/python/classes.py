"""
Python class graph (design doc 08, section 4.4): base classes, C3 linearization (MRO) and attribute lookup through it.

A base is resolved like any name used where the class statement stands (the class header is evaluated in the
ENCLOSING scope). The MRO is only trusted as far as it is known:

  COMPLETE   every base is an internal class (or `object`): lookups are conclusive, a missing name is missing
  EXTERNAL   some base is outside the repository (`Exception`, `models.Model`): names found in internal classes
             BEFORE the first external node are provable; reaching an external node first proves nothing
  UNKNOWN    a base could not be resolved (ambiguous, dynamic, generic call, ...): only the class's own body is
             provable
  INVALID    C3 failed or the inheritance is cyclic: treated like UNKNOWN

Nothing here guesses: a name that is not found in a proven part of the MRO is not-found, and one that might live in
an unproven part is `external_base` / `mro_incomplete`.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional

from ..layer import FileFacts, LayerView, SymbolFacts
from ..types import EvidenceBuilder
from .outcomes import Outcome

OBJECT_ATTRS = frozenset(dir(object))
FUNCTION_TYPES = ("FUNCTION", "METHOD")
DEFINITION_TYPES = ("FUNCTION", "METHOD", "CLASS")
PROPERTY_DECORATORS = frozenset({"property", "cached_property", "setter", "getter", "deleter", "abstractproperty"})
MAX_MRO_SHOWN = 6


@dataclass(frozen=True)
class MroNode:
    kind: str                        # "class" | "external"
    symbol_id: Optional[uuid.UUID]
    qualname: str


@dataclass
class Mro:
    nodes: list[MroNode]
    state: str                       # COMPLETE | EXTERNAL | UNKNOWN | INVALID

    @property
    def conclusive(self) -> bool:
        return self.state == "COMPLETE"


@dataclass
class BaseRef:
    index: int
    text: str
    kind: str                        # class | object | external | unknown
    symbol_id: Optional[uuid.UUID]
    outcome: Outcome
    ev: EvidenceBuilder
    generic: bool = False


@dataclass
class Member:
    kind: str                        # FOUND | PROPERTY | DATA | AMBIGUOUS | EXTERNAL | INCOMPLETE | OBJECT | NOTFOUND
    symbol: Optional[SymbolFacts] = None
    owner: Optional[SymbolFacts] = None
    external: Optional[MroNode] = None
    candidates: list[SymbolFacts] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)


def _dec_name(text: str) -> str:
    return text.split("(")[0].strip().split(".")[-1]


def c3_merge(seqs: list[list[MroNode]]) -> Optional[list[MroNode]]:
    seqs = [list(s) for s in seqs if s]
    out: list[MroNode] = []
    while seqs:
        for s in seqs:
            head = s[0]
            if not any(head in t[1:] for t in seqs):
                break
        else:
            return None
        out.append(head)
        for t in seqs:
            if t and t[0] == head:
                del t[0]
        seqs = [t for t in seqs if t]
    return out


class ClassGraph:
    def __init__(self, view: LayerView, evaluate: Callable[[list[str], FileFacts, Optional[SymbolFacts], EvidenceBuilder], Outcome]):
        self.view = view
        self._evaluate = evaluate
        self._bases: dict[uuid.UUID, list[BaseRef]] = {}
        self._mro: dict[uuid.UUID, Mro] = {}
        self._active: set[uuid.UUID] = set()
        self._data: dict[uuid.UUID, frozenset[str]] = {}
        self._subclasses: Optional[dict[uuid.UUID, list[SymbolFacts]]] = None

    # ------------------------------------------------------------------ classes and their bases

    def classes(self) -> list[SymbolFacts]:
        return sorted((s for s in self.view.symbols.values() if s.type == "CLASS"),
                      key=lambda s: (self.view.path_of(s.file_id), s.start_line, s.qualified_name))

    def metaclass(self, cls: SymbolFacts) -> Optional[str]:
        kw = cls.extra.get("class_keywords")
        return kw.get("metaclass") if isinstance(kw, dict) else None

    def bases(self, cls: SymbolFacts) -> list[BaseRef]:
        hit = self._bases.get(cls.symbol_id)
        if hit is not None:
            return hit
        from .calls import dotted_parts                       # late: calls imports this module
        file = self.view.files[cls.file_id]
        scope = self.view.symbols.get(cls.parent_id) if cls.parent_id else None
        out: list[BaseRef] = []
        for i, raw in enumerate(cls.base_classes):
            text = raw.strip()
            generic = "[" in text
            parts = dotted_parts(text.split("[", 1)[0] if generic else text)
            ev = EvidenceBuilder("class_base").step("class", file=file.path, line=cls.start_line, name=cls.qualified_name)
            ev.step("base", text=text[:60], index=i)
            ev.consulted(file.path, file.parse_status)
            if generic:
                ev.caveat("generic_alias")
            if parts is None:
                out.append(BaseRef(i, text, "unknown", None, Outcome("UNRESOLVED", "class_base", reason="unsupported_construct"), ev))
                continue
            res = self._evaluate(parts, file, scope, ev)
            out.append(self._classify(i, text, res, cls, ev, generic))
        self._bases[cls.symbol_id] = out
        return out

    def _classify(self, i: int, text: str, res: Outcome, cls: SymbolFacts, ev: EvidenceBuilder, generic: bool) -> BaseRef:
        if res.kind == "LINK" and res.member_kind == "symbol" and res.symbol_id is not None:
            base = self.view.symbols[res.symbol_id]
            if base.type == "CLASS" and base.symbol_id != cls.symbol_id:
                f = self.view.files[base.file_id]
                ev.consulted(f.path, f.parse_status).target_key(f.path, base.qualified_name)
                return BaseRef(i, text, "class", base.symbol_id,
                               Outcome("LINK", "class_base", file_id=base.file_id, symbol_id=base.symbol_id, member_kind="symbol"), ev, generic)
            reason = "cycle" if base.symbol_id == cls.symbol_id else "unsupported_construct"
            return BaseRef(i, text, "unknown", None, Outcome("UNRESOLVED", "class_base", reason=reason), ev, generic)
        if res.kind == "EXTERNAL" and (res.external or {}).get("is_module"):
            return BaseRef(i, text, "unknown", None, Outcome("UNRESOLVED", "class_base", reason="unsupported_construct"), ev, generic)
        if res.kind == "EXTERNAL":
            ext = res.external or {}
            kind = "object" if ext.get("origin") == "builtin" and ext.get("qualname") == "object" else "external"
            return BaseRef(i, text, kind, None, Outcome("EXTERNAL", "class_base", external=ext), ev, generic)
        if res.kind == "AMBIGUOUS":
            return BaseRef(i, text, "unknown", None, Outcome("AMBIGUOUS", "class_base", reason=res.reason, candidates=res.candidates), ev, generic)
        if res.kind == "LINK":                                # a module, variable or function used as a base
            return BaseRef(i, text, "unknown", None, Outcome("UNRESOLVED", "class_base", reason="unsupported_construct"), ev, generic)
        return BaseRef(i, text, "unknown", None, Outcome("UNRESOLVED", "class_base", reason=res.reason or "unsupported_construct"), ev, generic)

    # ------------------------------------------------------------------ MRO

    def mro(self, cls: SymbolFacts) -> Mro:
        hit = self._mro.get(cls.symbol_id)
        if hit is not None:
            return hit
        own = MroNode("class", cls.symbol_id, cls.qualified_name)
        if cls.symbol_id in self._active:
            return Mro([own], "INVALID")                     # cyclic inheritance
        self._active.add(cls.symbol_id)
        try:
            lins: list[list[MroNode]] = []
            heads: list[MroNode] = []
            known = True
            for b in self.bases(cls):
                if b.kind == "class":
                    sub = self.mro(self.view.symbols[b.symbol_id])
                    if sub.state in ("UNKNOWN", "INVALID"):
                        known = False
                    lins.append(sub.nodes)
                    heads.append(sub.nodes[0])
                elif b.kind == "external":
                    node = MroNode("external", None, (b.outcome.external or {}).get("qualname", b.text))
                    lins.append([node])
                    heads.append(node)
                elif b.kind == "unknown":
                    known = False
        finally:
            self._active.discard(cls.symbol_id)
        if not known:
            result = Mro([own], "UNKNOWN")
        else:
            merged = c3_merge([*lins, heads])
            if merged is None:
                result = Mro([own], "INVALID")
            else:
                nodes = [own, *merged]
                result = Mro(nodes, "EXTERNAL" if any(n.kind == "external" for n in nodes) else "COMPLETE")
        self._mro[cls.symbol_id] = result
        return result

    def describe(self, mro: Mro) -> dict:
        names = [n.qualname for n in mro.nodes[:MAX_MRO_SHOWN]]
        return {"chain": names + (["..."] if len(mro.nodes) > MAX_MRO_SHOWN else []), "state": mro.state}

    # ------------------------------------------------------------------ members

    def defs(self, cls: SymbolFacts, name: str) -> list[SymbolFacts]:
        return [c for c in self.view.children.get(cls.symbol_id, ()) if c.name == name and c.type in DEFINITION_TYPES]

    def data_attributes(self, cls: SymbolFacts) -> frozenset[str]:
        """Names bound as DATA on the class: class variables, `cls.x = ...` and `self.x = ...` in its methods."""
        hit = self._data.get(cls.symbol_id)
        if hit is None:
            names = {v.name for v in self.view.variables_by_symbol.get(cls.symbol_id, ()) if v.scope == "CLASS"}
            for m in self.view.children.get(cls.symbol_id, ()):
                if m.type == "METHOD":
                    names |= {v.name for v in self.view.variables_by_symbol.get(m.symbol_id, ()) if v.scope in ("INSTANCE", "CLASS")}
            hit = self._data[cls.symbol_id] = frozenset(names)
        return hit

    def lookup(self, cls: SymbolFacts, name: str, *, skip: int = 0) -> Member:
        """Find `name` on `cls` following its MRO, skipping the first `skip` nodes (1 = what `super()` sees)."""
        mro = self.mro(cls)
        shadow = any(name in self.data_attributes(self.view.symbols[n.symbol_id])
                     for n in mro.nodes[skip:] if n.kind == "class")
        for idx, node in enumerate(mro.nodes):
            if idx < skip:
                continue
            if node.kind == "external":
                return Member("EXTERNAL", external=node)
            c = self.view.symbols[node.symbol_id]
            found = self.defs(c, name)
            if found:
                member = self._pick(found, c)
                if shadow and member.kind == "FOUND":
                    member.caveats.append("shadowing_possible")
                return member
            if name in self.data_attributes(c):
                return Member("DATA", owner=c)
        if mro.state in ("UNKNOWN", "INVALID"):
            return Member("INCOMPLETE")
        if mro.state == "EXTERNAL":
            return Member("INCOMPLETE")                      # unreachable: an external node returns above
        return Member("OBJECT") if name in OBJECT_ATTRS else Member("NOTFOUND")

    def _pick(self, found: list[SymbolFacts], owner: SymbolFacts) -> Member:
        decs = [{_dec_name(d) for d in s.decorators} for s in found]
        if any(d & PROPERTY_DECORATORS for d in decs):
            getter = next((s for s, d in zip(found, decs) if d & {"property", "cached_property", "abstractproperty"}), None)
            return Member("PROPERTY", getter, owner)
        if len(found) == 1:
            return Member("FOUND", found[0], owner)
        if all("overload" in d for d in decs[:-1]) and "overload" not in decs[-1]:
            return Member("FOUND", found[-1], owner)          # `@overload` stubs are replaced by the implementation
        return Member("AMBIGUOUS", owner=owner, candidates=list(found))

    def init_of(self, cls: SymbolFacts) -> tuple[str, Optional[SymbolFacts]]:
        """('explicit', def) | ('external', None) | ('none', None) | ('unknown', None) for the class's `__init__`."""
        m = self.lookup(cls, "__init__")
        if m.kind == "FOUND":
            return "explicit", m.symbol
        if m.kind == "EXTERNAL":
            return "external", None
        if m.kind in ("OBJECT", "NOTFOUND"):
            return "none", None
        return "unknown", None

    # ------------------------------------------------------------------ subclasses

    def overriders(self, cls: SymbolFacts, name: str) -> list[str]:
        """Qualified names of the subclasses of `cls` that define `name` themselves (who may receive a dynamic call)."""
        if self._subclasses is None:
            idx: dict[uuid.UUID, list[SymbolFacts]] = {}
            for c in self.classes():
                for n in self.mro(c).nodes[1:]:
                    if n.kind == "class":
                        idx.setdefault(n.symbol_id, []).append(c)
            self._subclasses = idx
        subs = [c for c in self._subclasses.get(cls.symbol_id, ()) if self.defs(c, name)]
        return sorted(c.qualified_name for c in subs)
