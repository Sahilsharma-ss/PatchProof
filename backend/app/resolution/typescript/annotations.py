"""Reading the few type-annotation shapes the resolver can use. Anything else is "no usable type", never a guess."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_IDENT = r"[A-Za-z_$][\w$]*"
_NAME = re.compile(rf"^{_IDENT}(?:\.{_IDENT})*$")
_ABSENT = {"null", "undefined"}
_NO_CLASS = {"any", "unknown", "never", "void", "string", "number", "boolean", "bigint", "symbol", "object", "this", "undefined", "null"}


@dataclass(frozen=True)
class TypeRef:
    kind: str                      # NAME | UNION | NONE
    name: Optional[str] = None     # NAME: dotted type name, type arguments dropped
    parts: tuple[str, ...] = ()    # UNION: the non-null alternatives as written


def _split_top(text: str, sep: str) -> list[str]:
    out, depth, cur, quote = [], 0, [], None
    for ch in text:
        if quote:
            cur.append(ch)
            quote = None if ch == quote else quote
            continue
        if ch in "'\"`":
            quote = ch
        elif ch in "<([{":
            depth += 1
        elif ch in ">)]}":
            depth -= 1
        if ch == sep and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur).strip())
    return out


def _strip_generics(t: str) -> str:
    i = t.find("<")
    return t[:i].strip() if i > 0 and t.endswith(">") else t


def parse_type(text: Optional[str]) -> TypeRef:
    t = (text or "").strip()
    if t.startswith(":"):
        t = t[1:].strip()
    while t.startswith("readonly "):
        t = t[9:].strip()
    if not t:
        return TypeRef("NONE")
    parts = [p for p in _split_top(t, "|") if p and p not in _ABSENT]
    if len(parts) > 1:
        return TypeRef("UNION", parts=tuple(parts))
    if not parts:
        return TypeRef("NONE")
    one = parts[0]
    if one.startswith("(") and one.endswith(")"):
        one = one[1:-1].strip()
    if "&" in one or one.endswith("[]") or one.startswith(("typeof ", "keyof ", "{", "[", "(", "new ")) or "=>" in one:
        return TypeRef("NONE")
    one = _strip_generics(one)
    if not _NAME.match(one) or one in _NO_CLASS:
        return TypeRef("NONE")
    return TypeRef("NAME", name=one)
