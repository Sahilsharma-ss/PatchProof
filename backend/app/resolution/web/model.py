"""Per-document views of the stored HTML facts, built once per resolver instance. Pure functions of the layer."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..layer import FileFacts, LayerView, SymbolFacts

HTML_TYPES = frozenset({"HTML_ELEMENT", "HTML_FORM", "HTML_INPUT", "HTML_SCRIPT", "HTML_STYLE"})


def attrs_of(s: SymbolFacts) -> dict:
    a = s.extra.get("attrs") if isinstance(s.extra, dict) else None
    return a if isinstance(a, dict) else {}


def file_attrs(f: FileFacts) -> dict:
    a = f.extra.get("attrs") if isinstance(f.extra, dict) else None
    return a if isinstance(a, dict) else {}


@dataclass
class HtmlDoc:
    file: FileFacts
    elements: list[SymbolFacts] = field(default_factory=list)          # document order
    ids: dict[str, list[SymbolFacts]] = field(default_factory=dict)
    anchor_names: dict[str, list[SymbolFacts]] = field(default_factory=dict)   # legacy <a name="x">
    by_qn: dict[str, SymbolFacts] = field(default_factory=dict)
    parent: dict[uuid.UUID, Optional[SymbolFacts]] = field(default_factory=dict)
    children: dict[uuid.UUID, list[SymbolFacts]] = field(default_factory=dict)
    templated: bool = False
    has_scripts: bool = False
    base_href: Optional[str] = None

    def tag(self, s: SymbolFacts) -> str:
        return attrs_of(s).get("tag", "")


def build_docs(view: LayerView) -> dict[uuid.UUID, HtmlDoc]:
    docs: dict[uuid.UUID, HtmlDoc] = {}
    for f in list(view.files.values()) + list(view.context_files.values()):
        if f.language != "html":
            continue
        fa = file_attrs(f)
        d = HtmlDoc(f, templated=bool(fa.get("template_engine")), base_href=fa.get("base_href"))
        for s in view.symbols_by_file.get(f.file_id, ()):
            if s.type not in HTML_TYPES:
                continue
            d.elements.append(s)
            a = attrs_of(s)
            d.by_qn[s.qualified_name] = s
            if a.get("id"):
                d.ids.setdefault(a["id"], []).append(s)
            if a.get("tag") == "a" and isinstance(a.get("attrs"), dict) and a["attrs"].get("name"):
                d.anchor_names.setdefault(a["attrs"]["name"], []).append(s)
            if s.type == "HTML_SCRIPT":
                d.has_scripts = True
            d.parent[s.symbol_id] = view.symbols.get(s.parent_id) if s.parent_id in view.symbols else None
            if s.parent_id is not None:
                d.children.setdefault(s.parent_id, []).append(s)
        d.elements.sort(key=lambda s: (s.start_line, attrs_of(s).get("column", 0), s.qualified_name))
        docs[f.file_id] = d
    return docs
