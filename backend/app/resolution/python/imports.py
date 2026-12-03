"""
Python import resolution (design doc 08, sections 4.2-4.3).

Every import row gets one Resolution:
  import a.b.c [as x]        -> the module file (EXACT), EXTERNAL (stdlib / third party), AMBIGUOUS (several roots)
  from m import n            -> the definition (file + symbol), a variable (file), or a submodule (file); member
                                first, then submodule: Python's own order
  from m import *            -> the module file
Evidence names every file consulted. A result never rests on a name match alone: each step is a lookup in the
module index or in a file's namespace, and an incomplete (PARTIAL/FAILED) file can only lower the status.
"""
from __future__ import annotations

import sys
import uuid
from dataclasses import dataclass
from typing import Optional

from ..layer import FileFacts, ImportFacts, LayerView
from ..types import Candidate, EvidenceBuilder, Resolution
from .facts import relative_level
from .modules import ModuleEntry, ModuleIndex
from ..outcomes import Outcome, make_resolution
from .namespace import ModuleNamespace, build_namespace

STDLIB = frozenset(sys.stdlib_module_names)
PYTHON_VERSION = f"{sys.version_info.major}.{sys.version_info.minor}"
MAX_DEPTH = 8


@dataclass
class ModuleLookup:
    kind: str                        # FILE | NAMESPACE | AMBIGUOUS | EXTERNAL | MISSING
    entry: Optional[ModuleEntry] = None
    entries: tuple[ModuleEntry, ...] = ()
    root: Optional[str] = None
    name: Optional[str] = None       # dotted name relative to `root`
    origin: Optional[str] = None     # EXTERNAL: stdlib | third_party
    reason: Optional[str] = None     # MISSING
    caveats: tuple[str, ...] = ()


class ImportResolver:
    def __init__(self, view: LayerView, index: Optional[ModuleIndex] = None):
        self.view = view
        self.index = index or ModuleIndex(view)
        self._ns: dict[uuid.UUID, ModuleNamespace] = {}
        # import_id -> (resolution, evidence, height): `height` = hops of chain below the node, so the depth limit
        # is judged on the whole chain and does not depend on what happens to be memoized already.
        self._memo: dict[uuid.UUID, tuple[Resolution, EvidenceBuilder, Outcome, int]] = {}
        self._bound_memo: dict[uuid.UUID, tuple[Resolution, EvidenceBuilder, Outcome, int]] = {}
        self._deepest = 0
        self._active: set[tuple[str, uuid.UUID]] = set()
        # Counts results cut short by a cycle or the depth limit. Such a result depends on where the walk
        # started, so neither it nor anything computed from it is memoized: every top-level resolution is then
        # a function of the facts alone, whatever order (or subset) the imports are resolved in.
        self._taint = 0

    # ------------------------------------------------------------------ public

    def resolve_all(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        order = sorted((i for i in self.view.imports.values() if files is None or i.file_id in files),
                       key=lambda i: (self.view.path_of(i.file_id), i.line or 0, i.module, i.name or "", str(i.import_id)))
        return {i.import_id: self.resolve(i) for i in order}

    def resolve(self, imp: ImportFacts) -> Resolution:
        return self._resolve(imp, bound=False)[0]

    # ---- used by the call resolver (same module, same facts, same memo)

    def bound_value(self, imp: ImportFacts) -> tuple[Outcome, EvidenceBuilder]:
        """What the NAME an import statement binds denotes (`import a.b.c` binds the package `a`)."""
        _, ev, out = self._resolve(imp, bound=True)
        return out, ev

    def namespace(self, f: FileFacts) -> ModuleNamespace:
        return self._namespace(f)

    def module_member(self, f: FileFacts, name: str, ev: EvidenceBuilder) -> Outcome:
        """The module-level binding `name` of file `f` (attribute access on a module): never NOTFOUND."""
        if f.failed:
            ev.consulted(f.path, f.parse_status).step("module_failed", file=f.path)
            return Outcome("UNRESOLVED", "module_attr", reason="module_failed")
        found = self._member(f, name, ev, None, 0)
        return found if found.kind != "NOTFOUND" else self._not_found(f, name, found, ev, "module_attr")

    def submodule(self, f: FileFacts, name: str) -> Optional[FileFacts]:
        """`pkg.name` as a module, when `f` is the package `pkg` (a submodule reachable as an attribute)."""
        found = {self.index.in_root(e.root, f"{e.name}.{name}") for e in self.index.entries_of(f.file_id)}
        found.discard(None)
        files = {e.file_id for e in found}
        return self.view.files[next(iter(files))] if len(files) == 1 else None

    # ------------------------------------------------------------------ memo + cycle guard

    def _resolve(self, imp: ImportFacts, bound: bool) -> tuple[Resolution, EvidenceBuilder, Outcome]:
        memo = self._bound_memo if bound else self._memo
        key = ("b" if bound else "r", imp.import_id)
        depth = len(self._active) + 1                      # this node's level in the current chain

        hit = memo.get(imp.import_id)
        if hit is not None:
            res, ev, out, height = hit
            if depth + height <= MAX_DEPTH:
                self._deepest = max(self._deepest, depth + height)
                return res, ev, out
            return self._cut("import_depth", "depth_limit", imp)      # the chain below is too deep from here
        if key in self._active:
            return self._cut("import_cycle", "cycle", imp)
        if depth > MAX_DEPTH:
            return self._cut("import_depth", "depth_limit", imp)

        taint, outer_deepest = self._taint, self._deepest
        self._active.add(key)
        self._deepest = depth
        try:
            result, ev, out = self._compute(imp, bound)
        finally:
            self._active.discard(key)
        height = self._deepest - depth
        self._deepest = max(outer_deepest, self._deepest)
        if self._taint != taint:
            # Something below was cut short. Where it was cut depends on where the walk started, so the result
            # is replaced by one that does not: prefer unresolved over a result that depends on traversal order.
            ev = (EvidenceBuilder("import_chain")
                  .step("import", file=self.view.path_of(imp.file_id), line=imp.line, module=imp.module, name=imp.name)
                  .step("chain_unresolved", cause="cyclic_or_too_deep_reexport", limit=MAX_DEPTH))
            out = Outcome("UNRESOLVED", "import_chain", reason="import_unresolved")
            return self._make(out, ev), ev, out
        memo[imp.import_id] = (result, ev, out, height)
        return result, ev, out

    def _cut(self, method: str, reason: str, imp: ImportFacts) -> tuple[Resolution, EvidenceBuilder, Outcome]:
        """A result cut short by a cycle or the depth limit; see `_taint`."""
        self._taint += 1
        ev = EvidenceBuilder(method).step(reason, module=imp.module, name=imp.name, line=imp.line, limit=MAX_DEPTH)
        out = Outcome("UNRESOLVED", method, reason=reason)
        return self._make(out, ev), ev, out

    def _namespace(self, f: FileFacts) -> ModuleNamespace:
        ns = self._ns.get(f.file_id)
        if ns is None:
            ns = self._ns[f.file_id] = build_namespace(self.view, f)
        return ns

    # ------------------------------------------------------------------ one import

    def _compute(self, imp: ImportFacts, bound: bool) -> tuple[Resolution, EvidenceBuilder, Outcome]:
        file = self.view.files[imp.file_id]
        ev = EvidenceBuilder("import_module" if imp.name is None else "from_member")
        ev.step("import", file=file.path, line=imp.line, module=imp.module, name=imp.name, alias=imp.alias)
        if imp.is_type_checking:
            ev.caveat("type_checking_only")
        if imp.is_conditional:
            ev.caveat("conditional")

        if imp.name is None:
            module = imp.module
            if bound and not imp.alias and "." in module:
                module = module.split(".")[0]           # `import a.b.c` binds the package `a`
                ev.step("binds", name=module)
            look = self._find(module, 0, file, ev)
            outcome = self._module_outcome(look, ev, module, None)
        else:
            level = relative_level(imp)
            module = imp.module[level:] if level else imp.module
            look = self._find(module, level, file, ev)
            outcome = self._from_outcome(imp, look, ev, module)
        return self._make(outcome, ev), ev, outcome

    # ------------------------------------------------------------------ module lookup

    def _find(self, module: str, level: int, importer: FileFacts, ev: EvidenceBuilder) -> ModuleLookup:
        if level:
            return self._find_relative(module, level, importer, ev)
        return self._find_absolute(module, importer, ev)

    def _find_absolute(self, name: str, importer: FileFacts, ev: EvidenceBuilder) -> ModuleLookup:
        entries = self.index.lookup(name)
        top = name.split(".")[0]
        if len(entries) == 1:
            e = entries[0]
            caveats = (("shadows_stdlib",) if top in STDLIB else ()) + (("stub_only",) if e.is_stub else ())
            ev.step("module", name=name, file=e.path, root=e.root or ".")
            return ModuleLookup("FILE", e, (e,), e.root, name, caveats=caveats)
        if len(entries) > 1:
            own = [e for e in entries if e.root == self.index.base_of(importer.path)]
            if len(own) == 1:
                e = own[0]
                ev.step("module", name=name, file=e.path, root=e.root or ".", via="importer_root")
                return ModuleLookup("FILE", e, tuple(entries), e.root, name, caveats=("own_root",))
            ev.step("module", name=name, files=[e.path for e in entries], via="several_roots")
            return ModuleLookup("AMBIGUOUS", entries=tuple(entries), name=name)
        ns_roots = self.index.namespace_roots(name)
        if ns_roots:
            ev.step("module", name=name, via="namespace_package", root=ns_roots[0] or ".")
            return ModuleLookup("NAMESPACE", root=ns_roots[0], name=name)
        if self.index.is_internal_top(top):
            ev.step("module", name=name, via="missing_inside_internal_package")
            return ModuleLookup("MISSING", name=name, reason="module_not_found")
        origin = "stdlib" if top in STDLIB else "third_party"
        ev.step("module", name=name, via="not_in_repository", origin=origin)
        return ModuleLookup("EXTERNAL", name=name, origin=origin)

    def _find_relative(self, module: str, level: int, importer: FileFacts, ev: EvidenceBuilder) -> ModuleLookup:
        root, parts, fallback = self.index.package_of(importer.path)
        if level > len(parts):
            ev.step("relative", level=level, package=".".join(parts) or None, via="beyond_top_level")
            return ModuleLookup("MISSING", reason="relative_beyond_root")
        base = parts[: len(parts) - (level - 1)]
        name = ".".join(base + (module.split(".") if module else []))
        ev.step("relative", level=level, package=".".join(parts), name=name)
        extra = ("namespace_fallback",) if fallback else ()
        entry = self.index.in_root(root, name)
        if entry is not None:
            ev.step("module", name=name, file=entry.path, root=root or ".")
            return ModuleLookup("FILE", entry, (entry,), root, name, caveats=extra)
        if name in self.index.namespaces.get(root, ()):
            return ModuleLookup("NAMESPACE", root=root, name=name, caveats=extra)
        ev.step("module", name=name, via="missing")
        return ModuleLookup("MISSING", name=name, reason="module_not_found")

    # ------------------------------------------------------------------ outcomes

    def _module_outcome(self, look: ModuleLookup, ev: EvidenceBuilder, module: str, name: Optional[str]) -> Outcome:
        """The outcome when the statement names a module (plain import, star import, or a failed member lookup)."""
        method = ev.method
        if look.kind == "FILE":
            for c in look.caveats:
                ev.downgrade(c)
            f = self.view.files[look.entry.file_id]
            ev.consulted(f.path, f.parse_status)
            if f.failed:
                ev.downgrade("failed_file")
            ev.target_key(f.path)
            return Outcome("LINK", method, file_id=f.file_id, member_kind="module")
        if look.kind == "NAMESPACE":
            return Outcome("UNRESOLVED", method, reason="namespace_package")
        if look.kind == "AMBIGUOUS":
            return Outcome("AMBIGUOUS", method, reason="multiple_roots",
                           candidates=[Candidate(file_id=e.file_id, reason="root:" + (e.root or ".")) for e in look.entries])
        if look.kind == "EXTERNAL":
            qual = f"{module}.{name}" if name and name != "*" else module
            return Outcome("EXTERNAL", "external_" + look.origin, external={
                "module": module, "origin": look.origin, "qualname": qual, "python": PYTHON_VERSION,
                "is_module": name is None})
        return Outcome("UNRESOLVED", method, reason=look.reason)

    def _from_outcome(self, imp: ImportFacts, look: ModuleLookup, ev: EvidenceBuilder, module: str) -> Outcome:
        if look.kind != "FILE" and look.kind != "NAMESPACE":
            return self._module_outcome(look, ev, module, imp.name)
        for c in look.caveats:
            ev.downgrade(c)
        if imp.is_star:
            ev.method = "star_module"
            return self._module_outcome(look, ev, module, "*")

        f: Optional[FileFacts] = None
        found = Outcome("NOTFOUND")
        if look.kind == "FILE":
            f = self.view.files[look.entry.file_id]
            ev.consulted(f.path, f.parse_status)
            if f.failed:
                ev.step("module_failed", file=f.path)
                return Outcome("UNRESOLVED", "from_member", reason="module_failed")
            found = self._member(f, imp.name, ev, imp.import_id, 0)
            if found.kind != "NOTFOUND":
                return found
        # not a member of the module: Python then tries the submodule `module.name`
        sub = self.index.in_root(look.root, f"{look.name}.{imp.name}") if look.root is not None and look.name else None
        if sub is not None:
            sf = self.view.files[sub.file_id]
            ev.step("submodule", name=f"{look.name}.{imp.name}", file=sub.path)
            ev.consulted(sf.path, sf.parse_status)
            ev.target_key(sf.path)
            return Outcome("LINK", "from_submodule", file_id=sf.file_id, member_kind="module")
        if look.kind == "NAMESPACE":
            ev.step("member", name=imp.name, via="not_a_submodule_of_namespace_package")
            return Outcome("UNRESOLVED", "from_member", reason="member_not_found")
        assert f is not None
        return self._not_found(f, imp.name, found, ev, "from_member")

    def _not_found(self, f: FileFacts, name: str, found: Outcome, ev: EvidenceBuilder, method: str) -> Outcome:
        """Why a name is not a member of a module. A negative result is only trusted for a complete file."""
        if found.unknown_wildcard:
            return Outcome("UNRESOLVED", method, reason="wildcard_unknown")
        if not f.complete:
            ev.step("member", name=name, file=f.path, via="not_found_in_incomplete_file")
            return Outcome("UNRESOLVED", method, reason="module_incomplete")
        ev.step("member", name=name, file=f.path, via="not_found")
        return Outcome("UNRESOLVED", method, reason="member_not_found")

    # ------------------------------------------------------------------ members of a module

    def _member(self, f: FileFacts, name: str, ev: EvidenceBuilder, exclude: Optional[uuid.UUID], depth: int) -> Outcome:
        if depth > MAX_DEPTH:
            return Outcome("UNRESOLVED", reason="depth_limit")
        ns = self._namespace(f)
        ev.consulted(f.path, f.parse_status)
        bindings = [b for b in ns.bindings(name) if not (b[0] == "import" and b[1].import_id == exclude)]
        if bindings:
            return self._from_bindings(f, name, bindings, ev, depth)
        if ns.stars:
            return self._from_stars(f, name, ev, depth)
        return Outcome("NOTFOUND")

    def _from_bindings(self, f: FileFacts, name: str, bindings, ev: EvidenceBuilder, depth: int) -> Outcome:
        if len(bindings) == 1:
            return self._single_binding(f, name, bindings[0], ev, depth)

        kinds = {k for k, _ in bindings}
        ev.step("rebound", file=f.path, name=name, count=len(bindings))
        if kinds == {"def"}:
            return Outcome("AMBIGUOUS", reason="conditional_definitions",
                           candidates=[Candidate(symbol_id=s.symbol_id, reason=f"line:{s.start_line}") for _, s in bindings])
        if kinds == {"import"}:
            subs = [self._follow_import(i, f, EvidenceBuilder("from_reexport"), depth) for _, i in bindings]
            distinct = {(o.kind, o.file_id, o.symbol_id, (o.external or {}).get("qualname")) for o in subs}
            if len(distinct) == 1 and subs[0].kind in ("LINK", "EXTERNAL"):
                ev.caveat("multiple_equal_bindings")
                return self._single_binding(f, name, bindings[0], ev, depth)
            if all(o.kind == "LINK" for o in subs):
                cands = [Candidate(file_id=o.file_id) if o.symbol_id is None else Candidate(symbol_id=o.symbol_id)
                         for o in subs]
                return Outcome("AMBIGUOUS", reason="multiple_providers", candidates=cands)
        return Outcome("UNRESOLVED", reason="rebound")

    def _single_binding(self, f: FileFacts, name: str, binding, ev: EvidenceBuilder, depth: int) -> Outcome:
        kind, fact = binding
        if kind == "def":
            ev.step("member", file=f.path, name=name, via="definition", qualified_name=fact.qualified_name,
                    line=fact.start_line)
            ev.target_key(f.path, fact.qualified_name)
            return Outcome("LINK", "from_member", file_id=f.file_id, symbol_id=fact.symbol_id, member_kind="symbol")
        if kind == "var":
            ev.step("member", file=f.path, name=name, via="variable", line=fact.line)
            ev.caveat("member_is_variable")
            ev.target_key(f.path)
            return Outcome("LINK", "from_member", file_id=f.file_id, member_kind="variable")
        return self._follow_import(fact, f, ev, depth)

    def _follow_import(self, imp: ImportFacts, f: FileFacts, ev: EvidenceBuilder, depth: int) -> Outcome:
        """The name is itself imported by `f` (a re-export): adopt what that import resolves to."""
        if depth >= MAX_DEPTH:
            return Outcome("UNRESOLVED", "from_reexport", reason="depth_limit")
        res, sub, inner = self._resolve(imp, bound=True)
        ev.step("reexport", file=f.path, line=imp.line, module=imp.module, name=imp.name)
        ev.merge(sub)
        if res.status in ("EXACT", "INFERRED"):
            return Outcome("LINK", "from_reexport", file_id=res.target_file_id, symbol_id=res.target_symbol_id,
                           member_kind=inner.member_kind)
        if res.status == "EXTERNAL":
            return Outcome("EXTERNAL", "from_reexport", external=dict(sub._external or {}))
        if res.status == "AMBIGUOUS":
            return Outcome("AMBIGUOUS", "from_reexport", reason=res.reason, candidates=list(res.candidates))
        return Outcome("UNRESOLVED", "from_reexport", reason="import_unresolved")

    def _provided_names(self, p: FileFacts, depth: int, seen: set) -> Optional[set[str]]:
        """Names `from p import *` brings in; None when they cannot be known."""
        if p.failed or p.file_id in seen or depth > MAX_DEPTH:
            return None
        seen = seen | {p.file_id}
        ns = self._namespace(p)
        if ns.exports is not None:
            return set(ns.exports)
        names = {n for n in ns.bound_names() if not n.startswith("_")}
        for s in ns.stars:
            r = self.resolve(s)
            if r.status not in ("EXACT", "INFERRED") or r.target_file_id is None:
                return None
            inner = self._provided_names(self.view.files[r.target_file_id], depth + 1, seen)
            if inner is None:
                return None
            names |= {n for n in inner if not n.startswith("_")}
        return names

    def _from_stars(self, f: FileFacts, name: str, ev: EvidenceBuilder, depth: int) -> Outcome:
        ns = self._namespace(f)
        providers: list[tuple[ImportFacts, FileFacts]] = []
        unknown = False
        for s in ns.stars:
            r = self.resolve(s)
            if r.status not in ("EXACT", "INFERRED") or r.target_file_id is None:
                unknown = True
                continue
            p = self.view.files[r.target_file_id]
            names = self._provided_names(p, depth + 1, {f.file_id})
            if names is None:
                unknown = True
            elif name in names:
                providers.append((s, p))
        if not providers:
            return Outcome("NOTFOUND", unknown_wildcard=unknown)
        if len(providers) > 1 and any(s.is_conditional for s, _ in providers):
            return Outcome("AMBIGUOUS", reason="multiple_providers",
                           candidates=[Candidate(file_id=p.file_id) for _, p in providers])
        s, p = providers[-1]                                    # a later star import rebinds the name
        ev.step("star", file=f.path, line=s.line, module=s.module, provider=p.path)
        if len(providers) > 1:
            ev.caveat("star_order")
        if unknown:
            ev.downgrade("wildcard_unknown")
        out = self._member(p, name, ev, None, depth + 1)
        if out.kind == "LINK":
            out.method = "from_star"
        return out

    # ------------------------------------------------------------------ outcome -> Resolution

    def _make(self, o: Outcome, ev: EvidenceBuilder) -> Resolution:
        return make_resolution(o, ev)
