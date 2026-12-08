"""
URL -> repository file resolution for HTML and CSS references. A pure function of the layer's file PATHS (and the importing
document's `<base href>`): nothing is fetched, no server configuration is assumed beyond the documented heuristics.

Rules (each shows up as a caveat in the evidence, and a caveat caps the result at INFERRED):
  * `a/b.js`, `./a/b.js`, `../x.css`  relative to the importing file's directory (or to `<base href>` when the document has one)
  * `/a/b.js`   root-relative: the web root of a repository is not known, so every ancestor directory of the importer and the
                conventional roots (public, static, www, wwwroot, dist, src, assets, web, site, docs) are tried
                (`site_root_assumed`); one match INFERRED, several AMBIGUOUS `multiple_roots`
  * `dir/`      the directory's index.html/index.htm (`directory_index_assumed`)
  * `about`     `about.html` / `about.htm` when no file `about` exists (`extension_assumed`)
  * `?x=1`, ``  the importing document itself
  * a path that differs from an existing file only by letter case is NOT a match (`case_mismatch`): browsers on case-sensitive
    hosts will not find it
  * external (`http:`, `//cdn`), special (`mailto:`, `data:`, `javascript:`) and templated values never reach this module
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import Iterable, Optional
from urllib.parse import unquote

from app.services.parser.extractors.web_common import classify_url, split_url

from ..layer import FileFacts, LayerView

COMMON_ROOTS = ("public", "static", "www", "wwwroot", "dist", "src", "assets", "web", "site", "docs")
INDEX_NAMES = ("index.html", "index.htm")
PAGE_EXTENSIONS = (".html", ".htm")


@dataclass
class Lookup:
    kind: str                                   # FILE | AMBIGUOUS | MISSING | EXTERNAL | SPECIAL | DYNAMIC | OUTSIDE
    files: tuple[FileFacts, ...] = ()
    via: str = ""                               # how it was found (evidence)
    caveats: list[str] = field(default_factory=list)
    detail: Optional[str] = None                # MISSING: e.g. the case-mismatched path; EXTERNAL: host / scheme

    @property
    def file(self) -> Optional[FileFacts]:
        return self.files[0] if self.files else None


def normalize(path: str) -> Optional[str]:
    """Collapse `.` and `..`; None when the path climbs above the repository root."""
    parts: list[str] = []
    for seg in path.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(seg)
    return "/".join(parts)


def directory_of(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


class UrlIndex:
    def __init__(self, view: LayerView):
        self.view = view
        files = list(view.files.values()) + list(view.context_files.values())
        self.by_path: dict[str, FileFacts] = {f.path: f for f in files}
        self.by_lower: dict[str, list[str]] = {}
        for p in self.by_path:
            self.by_lower.setdefault(p.lower(), []).append(p)
        self.dirs: set[str] = set()
        for p in self.by_path:
            parts = p.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                self.dirs.add("/".join(parts[:i]))

    # ------------------------------------------------------------------ public
    def lookup(self, value: str, importer: FileFacts, base_href: Optional[str] = None) -> Lookup:
        kind = classify_url(value)
        if kind == "dynamic":
            return Lookup("DYNAMIC", via="template_marker")
        if kind == "external":
            return Lookup("EXTERNAL", via="scheme", detail=self._host(value))
        if kind == "special":
            return Lookup("SPECIAL", via="scheme", detail=value.strip().split(":", 1)[0].lower())
        path, _query, _frag = split_url(value)
        path = unquote(path)
        if path == "":
            return Lookup("FILE", (importer,), via="same_document")
        caveats: list[str] = []
        if base_href is not None and not path.startswith("/"):
            bk = classify_url(base_href)
            if bk in ("external", "dynamic", "special"):
                return Lookup("MISSING", via="base_href", detail=base_href, caveats=["base_href_unresolvable"])
            bpath = unquote(split_url(base_href)[0])
            base_dir = (bpath if bpath.endswith("/") else directory_of(bpath)) if bpath.startswith("/") else None
            if bpath.startswith("/"):
                return self._root_relative(posixpath.join(base_dir or "/", path), importer, caveats + ["base_href_applied"])
            base_dir = posixpath.join(directory_of(importer.path), bpath if bpath.endswith("/") else directory_of(bpath))
            return self._relative(base_dir, path, caveats + ["base_href_applied"])
        if path.startswith("/"):
            return self._root_relative(path, importer, caveats)
        return self._relative(directory_of(importer.path), path, caveats)

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _host(value: str) -> str:
        v = value.strip()
        v = v[2:] if v.startswith("//") else v.split("://", 1)[1] if "://" in v else v
        return v.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].lower()

    def _relative(self, base_dir: str, path: str, caveats: list[str]) -> Lookup:
        joined = normalize(f"{base_dir}/{path}" if base_dir else path)
        if joined is None:
            return Lookup("MISSING", via="outside_repository", detail=path, caveats=caveats)
        return self._probe(joined, path.endswith("/"), caveats)

    def _probe(self, rel: str, trailing_slash: bool, caveats: list[str]) -> Lookup:
        if not trailing_slash and rel in self.by_path:
            return Lookup("FILE", (self.by_path[rel],), via="exact_path", caveats=list(caveats))
        found: list[FileFacts] = []
        via = ""
        if rel in self.dirs or rel == "" or trailing_slash:
            found = [self.by_path[f"{rel}/{n}" if rel else n] for n in INDEX_NAMES if (f"{rel}/{n}" if rel else n) in self.by_path]
            via = "directory_index"
            if found:
                return self._pick(found, via, caveats + ["directory_index_assumed"])
        if not trailing_slash and "." not in rel.rsplit("/", 1)[-1]:
            found = [self.by_path[rel + e] for e in PAGE_EXTENSIONS if rel + e in self.by_path]
            if found:
                return self._pick(found, "extension_added", caveats + ["extension_assumed"])
        alt = [p for p in self.by_lower.get(rel.lower(), []) if p != rel]
        if alt:
            return Lookup("MISSING", via="case_mismatch", detail=alt[0], caveats=caveats + ["case_mismatch"])
        return Lookup("MISSING", via="not_found", detail=rel, caveats=caveats)

    def _pick(self, found: list[FileFacts], via: str, caveats: list[str]) -> Lookup:
        if len(found) == 1:
            return Lookup("FILE", (found[0],), via=via, caveats=caveats)
        return Lookup("AMBIGUOUS", tuple(found), via=via, caveats=caveats)

    def _root_relative(self, path: str, importer: FileFacts, caveats: list[str]) -> Lookup:
        rel = normalize(path.lstrip("/"))
        if rel is None:
            return Lookup("MISSING", via="outside_repository", detail=path, caveats=caveats)
        trailing = path.endswith("/")
        roots: list[str] = [""]
        d = directory_of(importer.path)
        while d:
            roots.append(d)
            d = directory_of(d)
        roots += [r for r in COMMON_ROOTS if r in self.dirs and r not in roots]
        hits: dict[str, Lookup] = {}
        mismatch: Optional[Lookup] = None
        for root in roots:
            lk = self._probe(f"{root}/{rel}" if root else rel, trailing, [])
            if lk.kind in ("FILE", "AMBIGUOUS"):
                for f in lk.files:
                    hits.setdefault(f.path, Lookup("FILE", (f,), via=lk.via, caveats=lk.caveats))
            elif lk.via == "case_mismatch" and mismatch is None:
                mismatch = lk
        extra = caveats + ["site_root_assumed"]
        if not hits:
            if mismatch is not None:
                return Lookup("MISSING", via="case_mismatch", detail=mismatch.detail, caveats=extra + ["case_mismatch"])
            return Lookup("MISSING", via="not_found", detail=path, caveats=extra)
        files = tuple(h.files[0] for h in hits.values())
        carried = sorted({c for h in hits.values() for c in h.caveats})
        if len(files) == 1:
            return Lookup("FILE", files, via="root_relative", caveats=extra + carried)
        return Lookup("AMBIGUOUS", files, via="multiple_roots", caveats=extra + carried)
