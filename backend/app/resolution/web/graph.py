"""
The static web graph of one layer: which documents link which stylesheets, which stylesheets import which, and what each file
defines (custom properties, @keyframes, @font-face). Everything is derived from stored facts and file paths only.

A style definition is VISIBLE to a file when the cascade could plausibly bring them together:
  * an HTML document sees its own <style> blocks and every stylesheet it links, with their @import chains;
  * a stylesheet sees itself and its @import chain, and, because stylesheets are used through documents, every sheet of every
    document that loads it. A stylesheet that no document in the repository loads has no known consumer (`consumers_known` False):
    only its own import chain is visible and results through it carry that caveat.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..layer import FileFacts, LayerView, ReferenceFacts, SymbolFacts
from .model import HtmlDoc, attrs_of
from .urls import Lookup, UrlIndex

CSS_TYPES = frozenset({"CSS_RULE", "CSS_SELECTOR", "CSS_AT_RULE", "CSS_LAYER", "CSS_KEYFRAMES", "CSS_FONT_FACE",
                       "CSS_CUSTOM_PROPERTY"})


@dataclass
class LinkedSheet:
    ref: ReferenceFacts
    sheet: FileFacts
    media: Optional[str] = None
    alternate: bool = False
    disabled: bool = False

    @property
    def unconditional(self) -> bool:
        return not self.alternate and not self.disabled and (not self.media or self.media.strip().lower() in ("all", "screen"))


class WebGraph:
    def __init__(self, view: LayerView, urls: UrlIndex, docs: dict[uuid.UUID, HtmlDoc]):
        self.view, self.urls, self.docs = view, urls, docs
        self.files: dict[uuid.UUID, FileFacts] = {f.file_id: f for f in view.files.values()
                                                  if f.language in ("html", "css")}
        self.customs: dict[str, list[SymbolFacts]] = {}
        self.keyframes: dict[str, list[SymbolFacts]] = {}
        self.faces: dict[str, list[SymbolFacts]] = {}
        self.selectors: dict[uuid.UUID, list[SymbolFacts]] = {}
        self.has_css: set[uuid.UUID] = set()
        for fid in self.files:
            for s in view.symbols_by_file.get(fid, ()):
                if s.type not in CSS_TYPES:
                    continue
                self.has_css.add(fid)
                a = attrs_of(s)
                if s.type == "CSS_CUSTOM_PROPERTY":
                    self.customs.setdefault(a.get("property") or s.name, []).append(s)
                elif s.type == "CSS_KEYFRAMES":
                    self.keyframes.setdefault(a.get("animation") or s.name, []).append(s)
                elif s.type == "CSS_FONT_FACE" and a.get("family"):
                    self.faces.setdefault(a["family"].lower(), []).append(s)
                elif s.type == "CSS_SELECTOR":
                    self.selectors.setdefault(fid, []).append(s)
        # imports of each file and stylesheet links of each document, resolved by path only
        self.imports: dict[uuid.UUID, list[FileFacts]] = {}
        self.links: dict[uuid.UUID, list[LinkedSheet]] = {}
        for fid, f in self.files.items():
            doc = docs.get(fid)
            base = doc.base_href if doc else None
            for r in view.references_by_file.get(fid, ()):
                if r.kind == "CSS_IMPORT" and not r.dynamic:
                    lk = urls.lookup(r.name, f, base)
                    if lk.kind == "FILE" and lk.file.language == "css" and lk.file.file_id != fid:
                        self.imports.setdefault(fid, []).append(lk.file)
                elif r.kind == "HTML_STYLESHEET_LINK" and not r.dynamic:
                    lk = urls.lookup(r.name, f, base)
                    if lk.kind == "FILE" and lk.file.language == "css":
                        self.links.setdefault(fid, []).append(LinkedSheet(
                            r, lk.file, r.extra.get("media"), bool(r.extra.get("alternate")), bool(r.extra.get("disabled"))))
        self._closure: dict[uuid.UUID, list[uuid.UUID]] = {}
        self._doc_sheets: dict[uuid.UUID, list[uuid.UUID]] = {}
        self.consumers: dict[uuid.UUID, list[uuid.UUID]] = {}
        for d in self.docs:
            for sid in self.doc_sheets(d):
                if sid != d:
                    self.consumers.setdefault(sid, []).append(d)

    # ------------------------------------------------------------------ closures
    def closure(self, fid: uuid.UUID) -> list[uuid.UUID]:
        """`fid` and everything it imports (transitively), imports first, cycle-safe."""
        got = self._closure.get(fid)
        if got is not None:
            return got
        out: list[uuid.UUID] = []
        seen: set[uuid.UUID] = set()

        def visit(x: uuid.UUID) -> None:
            if x in seen:
                return
            seen.add(x)
            for imp in self.imports.get(x, ()):
                visit(imp.file_id)
            out.append(x)

        visit(fid)
        self._closure[fid] = out
        return out

    def reaches(self, start: uuid.UUID, goal: uuid.UUID) -> bool:
        return goal in self.closure(start)

    def doc_sheets(self, doc_id: uuid.UUID) -> list[uuid.UUID]:
        """The files whose rules a document uses: linked sheets (imports first) then the document's own <style> blocks."""
        got = self._doc_sheets.get(doc_id)
        if got is not None:
            return got
        out: list[uuid.UUID] = []
        for ln in self.links.get(doc_id, ()):
            for x in self.closure(ln.sheet.file_id):
                if x not in out:
                    out.append(x)
        if doc_id in self.has_css or doc_id in self.imports:
            out.append(doc_id)
            for imp in self.imports.get(doc_id, ()):
                for x in self.closure(imp.file_id):
                    if x not in out:
                        out.insert(0, x)
        self._doc_sheets[doc_id] = out
        return out

    def declared_scope(self, fid: uuid.UUID) -> set[uuid.UUID]:
        """The files `fid` certainly pulls in itself: its own import chain."""
        return set(self.closure(fid))

    def visible(self, fid: uuid.UUID) -> set[uuid.UUID]:
        if fid in self.docs:
            return set(self.doc_sheets(fid)) | {fid}
        vis = set(self.closure(fid))
        for d in self.consumers.get(fid, ()):
            vis |= set(self.doc_sheets(d))
        return vis

    def consumers_known(self, fid: uuid.UUID) -> bool:
        return fid in self.docs or bool(self.consumers.get(fid))
