"""
A deliberately tiny fake language ("toy") used ONLY by tests, to prove that a new language plugs into the shared
framework without touching it. It has everything a real language needs, in about 100 lines:

  * an extractor (`parse_toy_tree`): FileInfo objects, as a real extractor would emit them
  * a resolver (`ToyResolver`): a LanguageResolver subclass that uses only the shared types
  * a benchmark descriptor (`TOY_BENCHMARK`) with its own comment marker `//=>`
  * a reason code of its own (`toy_duplicate`)

Source syntax, one statement per line, `//` starts a comment:
    import <module>        (module = another file's stem, e.g. `b` -> b.toy; anything else is external)
    def <name>             (starts a function; calls below it belong to it)
    call <name>            (call a function of this file or of an imported module)
    call <module>.<name>
"""
from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from app.resolution.base import LanguageResolver
from app.resolution.types import Candidate, EvidenceBuilder, Resolution, register_reasons
from app.services.parser.models.parser_models import CallInfo, FileInfo, ImportInfo, SymbolInfo
from tests.benchmarks.resolution.harness.languages import BenchmarkLanguage

register_reasons("toy", ("toy_duplicate",))


# ------------------------------------------------------------------ extractor

def parse_toy_file(path: Path, root: Path) -> FileInfo:
    text = path.read_text(encoding="utf-8")
    rel = path.relative_to(root).as_posix()
    info = FileInfo(file_path=str(path), language="toy", relative_path=rel, module_name=path.stem,
                    content_hash=hashlib.sha256(text.encode()).hexdigest(), end_line=max(1, len(text.splitlines())))
    current: SymbolInfo | None = None
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("//")[0].strip()
        if not line:
            continue
        word, _, rest = line.partition(" ")
        if word == "import":
            info.imports.append(ImportInfo(module=rest.strip(), start_line=n, end_line=n))
        elif word == "def":
            current = SymbolInfo(name=rest.strip(), symbol_type="FUNCTION", start_line=n, end_line=n,
                                 qualified_name=rest.strip(), symbol_id=f"{rel}::{rest.strip()}#{n}",
                                 decorated_start_line=n)
            info.symbols.append(current)
        elif word == "call":
            receiver, _, name = rest.strip().rpartition(".")
            call = CallInfo(called_name=name, receiver=receiver or None, start_line=n, end_line=n, callee_expr=rest.strip(),
                            call_kind="ATTRIBUTE" if receiver else "NAME")
            (current.calls if current else info.module_calls).append(call)
    return info


def parse_toy_tree(root: Path) -> list[FileInfo]:
    return [parse_toy_file(p, root) for p in sorted(root.rglob("*.toy"))]


TOY_BENCHMARK = BenchmarkLanguage(name="toy", file_languages=("toy",), extensions=(".toy",), comment_marker="//=>",
                                  parse=parse_toy_tree)


# ------------------------------------------------------------------ resolver

class ToyResolver(LanguageResolver):
    name = "toy"
    languages = ("toy",)
    version = 1
    handles_calls = True

    def __init__(self, view):
        super().__init__(view)
        self._by_stem = {f.path.rsplit("/", 1)[-1].removesuffix(".toy"): f for f in view.files.values()}

    def _defs(self, file_id, name):
        return [s for s in self.view.symbols_by_file.get(file_id, ()) if s.name == name and s.parent_id is None]

    def _import_target(self, imp):
        return self._by_stem.get(imp.module)

    def resolve_imports(self, files=None) -> dict[uuid.UUID, Resolution]:
        out = {}
        for imp in self.view.imports.values():
            if files is not None and imp.file_id not in files:
                continue
            ev = EvidenceBuilder("toy_import").step("import", module=imp.module)
            target = self._import_target(imp)
            if target is None:
                out[imp.import_id] = Resolution("EXTERNAL", "toy_import", ev.external(module=imp.module,
                                                origin="third_party", qualname=imp.module).build())
            else:
                ev.consulted(target.path, target.parse_status).target_key(target.path)
                out[imp.import_id] = Resolution(ev.status_if_linked(), "toy_import", ev.build(), target_file_id=target.file_id)
        return out

    def resolve_calls(self, files=None) -> dict[uuid.UUID, Resolution]:
        out = {}
        for call in self.view.calls.values():
            if files is not None and call.file_id not in files:
                continue
            file = self.view.files[call.file_id]
            ev = EvidenceBuilder("toy_call").step("call", file=file.path, line=call.line, expr=call.callee_expr)
            imports = [i for i in self.view.imports_by_file.get(call.file_id, ())]
            if call.receiver:                                         # module.name
                imp = next((i for i in imports if i.module == call.receiver), None)
                target = self._import_target(imp) if imp else None
                if imp is None:
                    out[call.call_id] = Resolution("UNRESOLVED", "toy_call", ev.build(), reason="untyped_receiver")
                elif target is None:
                    out[call.call_id] = Resolution("EXTERNAL", "toy_call", ev.external(
                        module=call.receiver, origin="third_party", qualname=call.callee_expr).build())
                else:
                    out[call.call_id] = self._pick(call, ev, [s for s in self._defs(target.file_id, call.called_name)])
                continue
            local = self._defs(call.file_id, call.called_name)
            if local:
                out[call.call_id] = self._pick(call, ev, local)
                continue
            found = [s for i in imports if (t := self._import_target(i)) for s in self._defs(t.file_id, call.called_name)]
            out[call.call_id] = self._pick(call, ev, found)
        return out

    def _pick(self, call, ev, symbols):
        if not symbols:
            return Resolution("UNRESOLVED", "toy_call", ev.build(), reason="name_not_found")
        if len({s.file_id for s in symbols}) > 1:
            cands = tuple(Candidate(symbol_id=s.symbol_id) for s in symbols)
            return Resolution("AMBIGUOUS", "toy_call", ev.build(), reason="multiple_providers", candidates=cands,
                              candidate_count=len(cands))
        if len(symbols) > 1:
            return Resolution("UNRESOLVED", "toy_call", ev.build(), reason="toy_duplicate")
        s = symbols[0]
        ev.target_key(self.view.path_of(s.file_id), s.qualified_name)
        return Resolution(ev.status_if_linked(), "toy_call", ev.build(), target_symbol_id=s.symbol_id)
