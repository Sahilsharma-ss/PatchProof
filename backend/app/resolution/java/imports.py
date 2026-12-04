"""
Java import resolution. Every import row gets one Resolution:

  import a.b.C;            the class (EXACT) when a.b.C is in the repository; EXTERNAL (JDK: stdlib, else third party) otherwise;
                           UNRESOLVED module_not_found when the package is in the repository but has no such class
  import a.b.C.D;          the nested type
  import a.b.*;            EXTERNAL for a package outside the repository; for a package inside it UNRESOLVED `package_wildcard`
                           (it binds many names and stands for no single target; each use is resolved by the call and type links)
  import static a.b.C.m;   the static method (several overloads: AMBIGUOUS `overloaded`) or a static field (the class' file); EXTERNAL
  import static a.b.C.*;   the class (EXACT) / EXTERNAL
"""
from __future__ import annotations

import uuid
from typing import Optional

from ..layer import ImportFacts, LayerView
from ..outcomes import Outcome, make_resolution
from ..types import Candidate, EvidenceBuilder, Resolution, register_reasons
from .engine import Ctx, Engine
from .names import origin_of

register_reasons("java", ("overloaded", "package_wildcard"))


class ImportResolver:
    def __init__(self, view: LayerView, engine: Engine):
        self.view = view
        self.eng = engine

    def resolve_all(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        order = sorted((i for i in self.view.imports.values() if files is None or i.file_id in files),
                       key=lambda i: (self.view.path_of(i.file_id), i.line or 0, i.module, i.name or "", str(i.import_id)))
        return {i.import_id: self.resolve(i) for i in order}

    def resolve(self, imp: ImportFacts) -> Resolution:
        f = self.view.files[imp.file_id]
        static = bool(imp.extra.get("is_static"))
        ev = EvidenceBuilder("import").step("import", file=f.path, line=imp.line, module=imp.module, name=imp.name, static=static or None)
        ev.consulted(f.path, f.parse_status)
        out = self._static(imp, ev) if static else self._plain(imp, ev)
        return make_resolution(out, ev, links_files=True)

    # ------------------------------------------------------------------ type imports

    def _plain(self, imp: ImportFacts, ev: EvidenceBuilder) -> Outcome:
        if imp.is_star:
            return self._on_demand(imp.module, ev)
        fqn = f"{imp.module}.{imp.name}"
        t = self.eng._by_fqn(fqn)
        return self._type_outcome(t, fqn, ev, "import_type")

    def _type_outcome(self, t, fqn: str, ev: EvidenceBuilder, method: str) -> Outcome:
        if t.kind == "CLASS":
            f = self.eng.file_of(t.symbol)
            ev.consulted(f.path, f.parse_status)
            ev.target_key(f.path, t.symbol.qualified_name)
            return Outcome("LINK", method, file_id=t.symbol.file_id, symbol_id=t.symbol.symbol_id, member_kind="symbol")
        if t.kind == "EXTERNAL":
            ev.step("type", fqn=fqn, via="not_in_repository")
            return Outcome("EXTERNAL", "external_" + origin_of(fqn), external={"module": fqn, "origin": origin_of(fqn), "qualname": fqn, "is_module": False})
        ev.step("type", fqn=fqn, via=t.name)
        return Outcome("UNRESOLVED", method, reason=t.name if t.name in ("member_not_found",) else "module_not_found")

    def _on_demand(self, module: str, ev: EvidenceBuilder) -> Outcome:
        cls = self.eng.by_fqn.get(module)
        if cls is not None:                                   # import a.b.Outer.*  : its member types
            f = self.eng.file_of(cls)
            ev.consulted(f.path, f.parse_status)
            ev.target_key(f.path, cls.qualified_name)
            return Outcome("LINK", "import_members", file_id=cls.file_id, symbol_id=cls.symbol_id, member_kind="symbol")
        if module in self.eng.packages or any(p.startswith(module + ".") for p in self.eng.packages):
            ev.step("package", name=module, via="in_repository")
            return Outcome("UNRESOLVED", "import_package", reason="package_wildcard")
        ev.step("package", name=module, via="not_in_repository")
        return Outcome("EXTERNAL", "external_" + origin_of(module + "."), external={"module": module, "origin": origin_of(module + "."), "qualname": module + ".*", "is_module": True})

    # ------------------------------------------------------------------ static imports

    def _static(self, imp: ImportFacts, ev: EvidenceBuilder) -> Outcome:
        t = self.eng._by_fqn(imp.module)
        if t.kind == "EXTERNAL":
            q = imp.module if imp.is_star or not imp.name else f"{imp.module}.{imp.name}"
            ev.step("type", fqn=imp.module, via="not_in_repository")
            return Outcome("EXTERNAL", "external_" + origin_of(imp.module), external={"module": imp.module, "origin": origin_of(imp.module), "qualname": q, "is_module": False})
        if t.kind != "CLASS":
            return Outcome("UNRESOLVED", "import_static", reason="module_not_found")
        cls = t.symbol
        f = self.eng.file_of(cls)
        ev.consulted(f.path, f.parse_status)
        if imp.is_star or not imp.name:
            ev.target_key(f.path, cls.qualified_name)
            return Outcome("LINK", "import_static_members", file_id=cls.file_id, symbol_id=cls.symbol_id, member_kind="symbol")
        ms, incomplete = self.eng.find_methods(cls, imp.name)
        ms = [m for m in ms if m.static]
        if len(ms) == 1:
            m = ms[0].symbol
            mf = self.eng.file_of(ms[0].owner)
            ev.consulted(mf.path, mf.parse_status)
            ev.target_key(mf.path, m.qualified_name)
            return Outcome("LINK", "import_static", file_id=m.file_id, symbol_id=m.symbol_id, member_kind="symbol")
        if len(ms) > 1:
            return Outcome("AMBIGUOUS", "import_static", reason="overloaded", candidates=[Candidate(symbol_id=m.symbol.symbol_id) for m in ms[:10]])
        decl, owner_cls, _ = self.eng.find_field(cls, imp.name)
        if decl is not None:                                  # a static field or constant: a value of its class's file
            of = self.eng.file_of(owner_cls)
            ev.target_key(of.path)
            return Outcome("LINK", "import_static", file_id=owner_cls.file_id, member_kind="variable")
        member_types = self.eng.member_types(cls, imp.name)
        if len(member_types) == 1:
            ev.target_key(f.path, member_types[0].qualified_name)
            return Outcome("LINK", "import_static", file_id=member_types[0].file_id, symbol_id=member_types[0].symbol_id, member_kind="symbol")
        _, external, complete = self.eng.ancestors(cls)
        return Outcome("UNRESOLVED", "import_static", reason="external_base" if external else "mro_incomplete" if not complete else "member_not_found")
