"""
JavaScript import and export resolution.

Every import row gets one Resolution:
  import d from "./m"          -> the default export of m (symbol), or the module (a CommonJS file's module.exports)
  import { x as y } from "./m" -> the export `x` of m: a function/class symbol, a variable (file), a module (file)
  import * as ns from "./m"    -> the module m (file)
  const m = require("./m")     -> module.exports of m (its default value for `module.exports = fn`, else the module)
  const { a } = require("./m") -> the export `a` of m
  export { x } from "./m"      -> the same lookup, bound to the exported name instead of a local one
  export * from "./m"          -> the module m
  "react", "node:fs", "fs"     -> EXTERNAL (third party / Node core), unless the specifier could name this repository
Exports follow ES module semantics: an explicit export beats `export *`; a name provided by two different `export *`
is ambiguous; an unknown (external, missing or opaque) source of exports is never read as "does not exist".
Evidence names every file consulted; an incomplete (PARTIAL/FAILED) file can only lower the status.
"""
from __future__ import annotations

import uuid
from typing import Optional

from ..layer import FileFacts, ImportFacts, LayerView
from ..outcomes import Outcome, make_resolution
from ..types import Candidate, EvidenceBuilder, Resolution, register_reasons
from .modules import ModuleIndex, ModuleLookup
from .scopes import Scopes

register_reasons("javascript", ("asset_module", "alias_unsupported", "opaque_exports"))

MAX_DEPTH = 8
Entry = tuple[Resolution, EvidenceBuilder, Outcome]


def _qual(module: str, name: Optional[str]) -> str:
    return module if name in (None, "*", "default") else f"{module}.{name}"


class ImportResolver:
    def __init__(self, view: LayerView, index: Optional[ModuleIndex] = None, scopes: Optional[Scopes] = None):
        self.view = view
        self.index = index or ModuleIndex(view)
        self.scopes = scopes or Scopes(view)
        self._memo: dict[uuid.UUID, tuple[Resolution, EvidenceBuilder, Outcome, int]] = {}
        self._deepest = 0
        self._active: set[uuid.UUID] = set()
        # results cut short by a cycle or the depth limit depend on where the walk started: never memoized, and the
        # row that depends on one is replaced by a canonical UNRESOLVED (same answer whatever the resolution order)
        self._taint = 0

    # ------------------------------------------------------------------ public

    def resolve_all(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        order = sorted((i for i in self.view.imports.values() if files is None or i.file_id in files),
                       key=lambda i: (self.view.path_of(i.file_id), i.line or 0, i.module, i.name or "", str(i.import_id)))
        return {i.import_id: self.resolve(i) for i in order}

    def resolve(self, imp: ImportFacts) -> Resolution:
        return self._resolve(imp)[0]

    def bound_value(self, imp: ImportFacts) -> tuple[Outcome, EvidenceBuilder]:
        """What the local NAME an import row binds denotes."""
        _, ev, out = self._resolve(imp)
        return out, ev

    def module_member(self, f: FileFacts, name: str, ev: EvidenceBuilder) -> Outcome:
        """Property access `ns.name` on a module object of file `f`: its export `name`."""
        out = self._export(f, name, ev, 1)
        return out if out.kind != "NOTFOUND" else self._not_found(f, out, ev, "namespace_member")

    # ------------------------------------------------------------------ memo + cycle guard

    def _resolve(self, imp: ImportFacts) -> Entry:
        depth = len(self._active) + 1
        hit = self._memo.get(imp.import_id)
        if hit is not None:
            res, ev, out, height = hit
            if depth + height <= MAX_DEPTH:
                self._deepest = max(self._deepest, depth + height)
                return res, ev, out
            return self._cut("import_depth", "depth_limit", imp)
        if imp.import_id in self._active:
            return self._cut("import_cycle", "cycle", imp)
        if depth > MAX_DEPTH:
            return self._cut("import_depth", "depth_limit", imp)
        taint, outer_deepest = self._taint, self._deepest
        self._active.add(imp.import_id)
        self._deepest = depth
        try:
            result, ev, out = self._compute(imp)
        finally:
            self._active.discard(imp.import_id)
        height = self._deepest - depth
        self._deepest = max(outer_deepest, self._deepest)
        if self._taint != taint:
            ev = (EvidenceBuilder("import_chain")
                  .step("import", file=self.view.path_of(imp.file_id), line=imp.line, module=imp.module, name=imp.name)
                  .step("chain_unresolved", cause="cyclic_or_too_deep_reexport", limit=MAX_DEPTH))
            out = Outcome("UNRESOLVED", "import_chain", reason="import_unresolved")
            return make_resolution(out, ev), ev, out
        self._memo[imp.import_id] = (result, ev, out, height)
        return result, ev, out

    def _cut(self, method: str, reason: str, imp: ImportFacts) -> Entry:
        self._taint += 1
        ev = EvidenceBuilder(method).step(reason, module=imp.module, name=imp.name, line=imp.line, limit=MAX_DEPTH)
        out = Outcome("UNRESOLVED", method, reason=reason)
        return make_resolution(out, ev), ev, out

    # ------------------------------------------------------------------ one import row

    def _compute(self, imp: ImportFacts) -> Entry:
        f = self.view.files[imp.file_id]
        kind = imp.extra.get("kind") or "import"
        ev = EvidenceBuilder("import")
        ev.step("import", file=f.path, line=imp.line, module=imp.module, name=imp.name, alias=imp.alias,
                form=kind if kind != "import" else None)
        if imp.is_type_checking:
            ev.caveat("type_only")
        if imp.is_conditional:
            ev.caveat("conditional")
        look = self.index.find(imp.module, f)
        out = self._outcome(imp, f, kind, look, ev)
        return make_resolution(out, ev), ev, out

    def _outcome(self, imp: ImportFacts, f: FileFacts, kind: str, look: ModuleLookup, ev: EvidenceBuilder) -> Outcome:
        name = imp.name
        if look.kind == "MISSING":
            ev.step("module", spec=imp.module, via=look.via)
            return Outcome("UNRESOLVED", "import_module", reason=look.reason)
        if look.kind == "EXTERNAL":
            ev.step("module", spec=imp.module, via=look.via, origin=look.origin)
            return Outcome("EXTERNAL", "external_" + look.origin, external={
                "module": look.module, "origin": look.origin, "qualname": _qual(look.module, name),
                "is_module": name in (None, "*")})
        if look.kind == "AMBIGUOUS":
            ev.step("module", spec=imp.module, files=[c.path for c in look.files], via=look.via)
            if name not in (None, "*", "default") or name == "default":
                over = self._member_over_files(look.files, name, ev)
                if over is not None:
                    return over
            return Outcome("AMBIGUOUS", "import_module", reason="multiple_providers",
                           candidates=[Candidate(file_id=c.file_id, reason=look.via) for c in look.files])
        target = look.file
        ev.step("module", spec=imp.module, file=target.path, via=look.via)
        ev.consulted(target.path, target.parse_status)
        if target.language != f.language:
            ev.downgrade("cross_language_module")           # a bundler / `allowJs` assumption (design doc 17, section 7)
        if target.failed:
            ev.step("module_failed", file=target.path)
            return Outcome("UNRESOLVED", "import_module", reason="module_failed")
        if name in (None, "*"):
            ev.method = "namespace" if name == "*" else "module"
            return self._module_value(target, ev, whole_module=(name == "*" or kind != "require"))
        if name == "default":
            return self._default_value(target, ev)
        out = self._export(target, name, ev, 1)
        return out if out.kind != "NOTFOUND" else self._not_found(target, out, ev, "import_named")

    def _member_over_files(self, files, name: str, ev: EvidenceBuilder) -> Optional[Outcome]:
        """The module could be any of `files`; when EVERY one exports `name` as a symbol, the import is ambiguous
        between those symbols (finite and proven). Anything less proves nothing about which is meant."""
        found = []
        for c in files:
            sub = EvidenceBuilder("probe")
            out = self._export(c, name, sub, 1)
            ev.consulted(c.path, c.parse_status)
            if out.kind != "LINK" or out.symbol_id is None:
                return None
            found.append(out.symbol_id)
        if len(set(found)) < 2:
            return None
        return Outcome("AMBIGUOUS", "import_module", reason="multiple_providers",
                       candidates=[Candidate(symbol_id=i, reason="several_modules") for i in sorted(set(found), key=str)])

    # ------------------------------------------------------------------ module objects and defaults

    def _is_cjs(self, f: FileFacts) -> bool:
        return f.extra.get("module_system") == "cjs"

    def _module_value(self, f: FileFacts, ev: EvidenceBuilder, whole_module: bool) -> Outcome:
        """The value of `require(f)` / `import * as ns` : the module object, or module.exports when that is a function/class."""
        if not whole_module and self._is_cjs(f) and "default" in (f.extra.get("export_targets") or {}):
            ev.step("module_exports", file=f.path, via="module.exports = value")
            out = self._export(f, "default", ev, 1)
            if out.kind != "NOTFOUND":
                return out
        ev.target_key(f.path)
        return Outcome("LINK", "namespace" if whole_module else "module", file_id=f.file_id, member_kind="module")

    def _default_value(self, f: FileFacts, ev: EvidenceBuilder) -> Outcome:
        """`import d from f`: ESM default export; a CommonJS file's module.exports (Node/bundler interop)."""
        has_default = "default" in (f.extra.get("export_targets") or {}) or "default" in self.scopes.file(f).named_reexports
        if self._is_cjs(f) and not has_default:
            ev.step("default_interop", file=f.path, via="cjs_module_exports_is_default")
            ev.target_key(f.path)
            return Outcome("LINK", "default_interop", file_id=f.file_id, member_kind="module")
        out = self._export(f, "default", ev, 1)
        return out if out.kind != "NOTFOUND" else self._not_found(f, out, ev, "import_default")

    # ------------------------------------------------------------------ exports of one file

    def _export(self, f: FileFacts, name: str, ev: EvidenceBuilder, depth: int, visited: tuple = ()) -> Outcome:
        """
        Export `name` of file `f` (ES module semantics). NOTFOUND = no such export, `unknown_wildcard` = cannot tell.
        `visited` is the ResolveExport resolve set: reaching the same (file, name) again through `export *` adds nothing.
        """
        if (f.file_id, name) in visited:
            return Outcome("NOTFOUND")
        visited = visited + ((f.file_id, name),)
        ev.consulted(f.path, f.parse_status)
        if f.failed:
            ev.step("module_failed", file=f.path)
            return Outcome("UNRESOLVED", "export", reason="module_failed")
        if depth > MAX_DEPTH:
            self._taint += 1
            return Outcome("UNRESOLVED", "export", reason="depth_limit")
        fs = self.scopes.file(f)
        targets = f.extra.get("export_targets") or {}
        if name in targets:
            ev.step("export", file=f.path, name=name, via="local", local=targets[name] if targets[name] != name else None)
            return self._local_export(f, targets[name], ev, depth)
        if name in (f.exports or ()):
            # `module.exports = { name() {...} }`: the extractor names the object's methods `default.<name>`
            owned = [x for x in self.view.symbols_by_file.get(f.file_id, ())
                     if x.parent_id is None and x.qualified_name == f"default.{name}" and x.type in ("METHOD", "FUNCTION")]
            if len(owned) == 1:
                ev.step("export", file=f.path, name=name, via="object_literal_method")
                ev.target_key(f.path, owned[0].qualified_name)
                return Outcome("LINK", "export", file_id=f.file_id, symbol_id=owned[0].symbol_id, member_kind="symbol")
        rows = fs.named_reexports.get(name)
        if rows:
            if len(rows) > 1:
                return Outcome("UNRESOLVED", "export", reason="rebound")
            return self._reexport(f, rows[0], ev, depth)
        if name in (f.exports or ()) and name != "*":
            # exported by an assignment that defines the value itself (`exports.k = Symbol()`, `module.exports = { k: 1 }`)
            ev.step("export", file=f.path, name=name, via="value_defined_by_the_export")
            ev.target_key(f.path)
            return Outcome("LINK", "export", file_id=f.file_id, member_kind="variable")
        if name != "default" and fs.star_reexports:
            return self._through_stars(f, fs.star_reexports, name, ev, depth, visited)
        return Outcome("NOTFOUND", unknown_wildcard=bool(f.extra.get("exports_opaque")))

    def _local_export(self, f: FileFacts, local: str, ev: EvidenceBuilder, depth: int) -> Outcome:
        fs = self.scopes.file(f)
        syms, imps, vars_ = self.pick_symbols(fs.symbols.get(local, []), bool(fs.imports.get(local) or fs.variables.get(local))), fs.imports.get(local, []), fs.variables.get(local, [])
        n = len(syms) + len(imps) + len(vars_)
        if n == 0:
            # nothing in the file declares the exported name: the export statement defines the value itself
            # (`export default <expression>`, `exports.x = <expression>`), which is a value of this module
            ev.step("export", file=f.path, name=local, via="value_defined_by_the_export")
            ev.target_key(f.path)
            return Outcome("LINK", "export", file_id=f.file_id, member_kind="variable")
        if n > 1:
            if len(syms) == n:
                ev.step("export", file=f.path, name=local, via="conditional_definitions")
                return Outcome("AMBIGUOUS", "export", reason="conditional_definitions",
                               candidates=[Candidate(symbol_id=s.symbol_id) for s in syms])
            return Outcome("UNRESOLVED", "export", reason="rebound")
        if syms:
            s = syms[0]
            ev.target_key(f.path, s.qualified_name)
            return Outcome("LINK", "export", file_id=f.file_id, symbol_id=s.symbol_id, member_kind="symbol")
        if imps:                                                      # import { x } from "./a"; export { x }
            ev.step("rebinds", name=local, line=imps[0].line)
            out, sub = self.bound_value(imps[0])
            ev.merge(sub)
            return out
        ev.target_key(f.path)
        return Outcome("LINK", "export", file_id=f.file_id, member_kind="variable")

    def pick_symbols(self, syms: list, has_value: bool = False) -> list:
        """Hook: the declarations of one exported name that count (TypeScript: overload sets, value over type). None here."""
        return syms

    def _reexport(self, f: FileFacts, imp: ImportFacts, ev: EvidenceBuilder, depth: int) -> Outcome:
        ev.step("reexport", file=f.path, module=imp.module, name=imp.name, line=imp.line)
        out, sub = self.bound_value(imp)               # the re-export row resolves exactly what it re-exports
        ev.merge(sub)
        return out

    def _through_stars(self, f: FileFacts, stars: list[ImportFacts], name: str, ev: EvidenceBuilder, depth: int, visited: tuple) -> Outcome:
        found: list[tuple[Outcome, EvidenceBuilder, ImportFacts]] = []
        unknown = bool(f.extra.get("exports_opaque"))
        for imp in stars:
            look = self.index.find(imp.module, f)
            if look.kind != "FILE":
                unknown = True                               # external / missing / ambiguous source: content not visible
                continue
            sub_ev = EvidenceBuilder("export_star")
            out = self._export(look.file, name, sub_ev, depth + 1, visited)
            if out.kind == "NOTFOUND":
                unknown = unknown or out.unknown_wildcard
                continue
            found.append((out, sub_ev, imp))
        if not found:
            return Outcome("NOTFOUND", unknown_wildcard=unknown)
        keys = {(o.kind, o.file_id, o.symbol_id, o.member_kind, o.reason, str(o.external)) for o, _, _ in found}
        if len(keys) > 1:
            cands = [Candidate(symbol_id=o.symbol_id) for o, _, _ in found if o.kind == "LINK" and o.symbol_id]
            if len(cands) == len(found) and len(cands) >= 2:
                return Outcome("AMBIGUOUS", "export_star", reason="multiple_providers", candidates=cands)
            return Outcome("UNRESOLVED", "export_star", reason="multiple_providers")
        out, sub_ev, imp = found[0]
        ev.step("export", file=f.path, name=name, via="star", module=imp.module, line=imp.line)
        ev.merge(sub_ev)
        if unknown:
            ev.downgrade("other_star_sources_unknown")
        return out

    def _not_found(self, f: FileFacts, found: Outcome, ev: EvidenceBuilder, method: str) -> Outcome:
        if found.unknown_wildcard:
            reason = "opaque_exports" if f.extra.get("exports_opaque") else "wildcard_unknown"
            ev.step("export", file=f.path, via="exports_not_fully_known")
            return Outcome("UNRESOLVED", method, reason=reason)
        if not f.complete:
            ev.step("export", file=f.path, via="not_found_in_incomplete_file")
            return Outcome("UNRESOLVED", method, reason="module_incomplete")
        ev.step("export", file=f.path, via="not_found")
        return Outcome("UNRESOLVED", method, reason="member_not_found")
