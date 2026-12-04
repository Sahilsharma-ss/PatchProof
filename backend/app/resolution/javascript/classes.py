"""
JavaScript classes: members, the single-inheritance chain, instance attribute types.

A class is a CLASS symbol. Its methods are the symbols whose parent is the class; `static` ones live on the class
itself. `Cls.name = function ...` (static assignment, tagged by the extractor) adds a static member too. The chain is
[the class, its base, its base's base, ...]; it is only as far as the `extends` expressions were proven:

  COMPLETE  ends in a class with no `extends`        EXTERNAL  ends in an `extends` of something outside the repository
  UNKNOWN   an `extends` could not be resolved       INVALID   inheritance cycle

A method found inside the proven part is a fact; a name not found is "not a member" only for a COMPLETE chain, and even
then members can be added at run time, so the caller reports it as unresolved, never as external or as a guess.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..layer import FileFacts, LayerView, SymbolFacts
from ..outcomes import Outcome
from ..types import EvidenceBuilder
from .expr import parse_new, split_chain


@dataclass
class BaseRef:
    index: int
    text: str
    outcome: Outcome
    ev: EvidenceBuilder


@dataclass
class Chain:
    classes: list[SymbolFacts] = field(default_factory=list)      # proven part, nearest first
    state: str = "COMPLETE"                                       # COMPLETE | EXTERNAL | UNKNOWN | INVALID


class ClassGraph:
    def __init__(self, view: LayerView, expression_outcome):
        """`expression_outcome(text, file, owner_symbol, ev) -> Outcome` resolves a base-class expression."""
        self.view = view
        self._expr = expression_outcome
        self._bases: dict[uuid.UUID, list[BaseRef]] = {}
        self._chains: dict[uuid.UUID, Chain] = {}
        self._members: dict[uuid.UUID, dict[tuple[str, bool], list[SymbolFacts]]] = {}
        self._building: set[uuid.UUID] = set()
        self._static_assigned: dict[tuple[uuid.UUID, str], list[SymbolFacts]] = {}
        for f in (*view.files.values(), *view.context_files.values()):
            tops = {s.name: s for s in view.symbols_by_file.get(f.file_id, ()) if s.parent_id is None and s.type == "CLASS"}
            for s in view.symbols_by_file.get(f.file_id, ()):
                if s.parent_id is None and s.type in ("METHOD", "FUNCTION") and "." in s.qualified_name \
                        and "static_assignment" in s.tags:
                    owner = tops.get(s.qualified_name.split(".")[0])
                    if owner is not None:
                        self._static_assigned.setdefault((owner.symbol_id, s.name), []).append(s)

    # ------------------------------------------------------------------ classes and members

    def classes(self) -> list[SymbolFacts]:
        return sorted((s for s in self.view.symbols.values() if s.type == "CLASS"),
                      key=lambda s: (self.view.path_of(s.file_id), s.start_line, s.qualified_name))

    def members(self, cls: SymbolFacts, name: str, static: bool) -> list[SymbolFacts]:
        """Definitions of `name` made directly in `cls` (instance members when static=False)."""
        out = [m for m in self.view.children.get(cls.symbol_id, ())
               if m.name == name and m.type in ("METHOD", "FUNCTION") and ("static" in m.tags) == static]
        if static:
            out += self._static_assigned.get((cls.symbol_id, name), [])
        return self.collapse(out)

    def collapse(self, defs: list[SymbolFacts]) -> list[SymbolFacts]:
        """Hook: definitions that are one member (TypeScript overload signatures). JavaScript: as they are."""
        return defs

    def attribute_owners(self, cls: SymbolFacts, name: str, static: bool) -> list:
        """Variable declarations of `this.name = ...` (or static fields) inside `cls`."""
        out = []
        for v in self.view.variables_by_file.get(cls.file_id, ()):
            owner = self.view.symbols.get(v.symbol_id) if v.symbol_id else None
            if v.name != name or owner is None:
                continue
            if static and v.scope == "CLASS" and owner.symbol_id == cls.symbol_id:
                out.append(v)
            elif not static and v.scope == "INSTANCE" and (owner.symbol_id == cls.symbol_id or owner.parent_id == cls.symbol_id):
                out.append(v)
        return out

    # ------------------------------------------------------------------ bases and chain

    def bases(self, cls: SymbolFacts) -> list[BaseRef]:
        got = self._bases.get(cls.symbol_id)
        if got is None:
            f = self.view.files[cls.file_id]
            parent = self.view.symbols.get(cls.parent_id) if cls.parent_id else None
            got = []
            for i, text in enumerate(cls.base_classes):
                ev = EvidenceBuilder("base").step("base", file=f.path, cls=cls.qualified_name, text=text, line=cls.start_line)
                got.append(BaseRef(i, text, self._expr(text, f, parent, ev), ev))
            self._bases[cls.symbol_id] = got
        return got

    def chain(self, cls: SymbolFacts) -> Chain:
        got = self._chains.get(cls.symbol_id)
        if got is not None:
            return got
        out = Chain([cls])
        seen = {cls.symbol_id}
        cur = cls
        while True:
            if cur.symbol_id in self._building:
                out.state = "INVALID"
                break
            self._building.add(cur.symbol_id)
            try:
                bases = self.bases(cur)
            finally:
                self._building.discard(cur.symbol_id)
            if not bases:
                out.state = "COMPLETE"
                break
            if len(bases) > 1:                         # JavaScript has one `extends`; more means the facts are not understood
                out.state = "UNKNOWN"
                break
            o = bases[0].outcome
            if o.kind == "EXTERNAL":
                out.state = "EXTERNAL"
                break
            if o.kind != "LINK" or o.symbol_id is None:
                out.state = "UNKNOWN"
                break
            nxt = self.view.symbols.get(o.symbol_id)
            if nxt is None or nxt.type not in ("CLASS", "INTERFACE"):
                out.state = "UNKNOWN"
                break
            if nxt.symbol_id in seen:
                out.state = "INVALID"
                break
            seen.add(nxt.symbol_id)
            out.classes.append(nxt)
            cur = nxt
        self._chains[cls.symbol_id] = out
        return out

    def lookup(self, cls: SymbolFacts, name: str, static: bool, *, start: int = 0):
        """
        (defining class, [definitions]) for the nearest class of the proven chain, from index `start`, that defines
        `name`; (None, []) when none does. Also reports a property/attribute of the same name (`conflict`).
        """
        ch = self.chain(cls)
        for k in range(start, len(ch.classes)):
            c = ch.classes[k]
            found = self.members(c, name, static)
            attrs = self.attribute_owners(c, name, static)
            if found or attrs:
                return c, found, attrs, ch
        return None, [], [], ch

    def describe(self, ch: Chain) -> dict:
        return {"chain": [c.qualified_name for c in ch.classes][:6], "state": ch.state}

    def file_of(self, s: SymbolFacts) -> FileFacts:
        return self.view.files[s.file_id]

    def attribute_class(self, cls: SymbolFacts, name: str, static: bool, resolve_new) -> tuple[Optional[SymbolFacts], list[str]]:
        """
        The class of `this.name` when EVERY assignment to it inside the proven chain is `new X(...)` of one class
        (`resolve_new(text, owner) -> SymbolFacts | None`). (None, []) otherwise: attributes can be assigned from
        anywhere, so this is an inference and the caller records the caveat.
        """
        ch = self.chain(cls)
        classes: set[uuid.UUID] = set()
        found: Optional[SymbolFacts] = None
        total = 0
        for c in ch.classes:
            for v in self.attribute_owners(c, name, static):
                total += 1
                owner = self.view.symbols.get(v.symbol_id)
                target = resolve_new(v.value or "", owner) if (v.value and parse_new(v.value) and not parse_new(v.value).rest) else None
                if target is None:
                    return None, []
                classes.add(target.symbol_id)
                found = target
        if total == 0 or len(classes) != 1:
            return None, []
        return found, ["attribute_assigned_in_class"]
