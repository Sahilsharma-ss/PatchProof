"""Reading Java type text. Generics are dropped, arrays kept as a dimension, annotations and modifiers ignored."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .names import PRIMITIVES

_IDENT = r"[A-Za-z_$][\w$]*"
_NAME = re.compile(rf"^{_IDENT}(?:\.{_IDENT})*$")
_ANN = re.compile(r"@\w+(?:\.\w+)*(?:\([^)]*\))?\s*")


@dataclass(frozen=True)
class TypeRef:
    kind: str                       # NAME | PRIMITIVE | VAR | UNION | NONE
    name: Optional[str] = None      # NAME: dotted name as written; PRIMITIVE: the keyword
    dims: int = 0                   # array dimensions (varargs count as one)
    parts: tuple[str, ...] = ()     # UNION (catch `A | B`)


def strip_generics(t: str) -> str:
    out, depth = [], 0
    for ch in t:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def parse_type(text: Optional[str]) -> TypeRef:
    t = _ANN.sub("", (text or "").strip())
    for kw in ("final ", "volatile "):
        while t.startswith(kw):
            t = t[len(kw):].strip()
    if not t:
        return TypeRef("NONE")
    if "|" in t:
        parts = tuple(strip_generics(p).strip() for p in t.split("|"))
        return TypeRef("UNION", parts=parts)
    dims = 0
    if t.endswith("..."):
        t, dims = t[:-3].strip(), 1
    t = strip_generics(t).strip()
    while t.endswith("[]"):
        t, dims = t[:-2].strip(), dims + 1
    if t == "var":
        return TypeRef("VAR")
    if t in PRIMITIVES:
        return TypeRef("PRIMITIVE", t, dims)
    if t.startswith("?") or not _NAME.match(t):
        return TypeRef("NONE")
    return TypeRef("NAME", t, dims)
