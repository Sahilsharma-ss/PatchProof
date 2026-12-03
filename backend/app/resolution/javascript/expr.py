"""The few expression shapes the resolver reads from stored text. Anything else is not guessed at."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_IDENT = r"[A-Za-z_$][\w$]*"
_MEMBER = rf"#?{_IDENT}"                                              # `this.#priv` private members
_CHAIN = re.compile(rf"^(?:{_IDENT}|this|super)(?:\??\.{_MEMBER})*$")
_NEW = re.compile(rf"^new\s+({_IDENT}(?:\.{_IDENT})*)\s*\(")


def split_chain(text: str) -> Optional[list[str]]:
    """`a.b?.c` -> ["a", "b", "c"]; None when the text is not a plain dotted chain of identifiers (or this/super)."""
    t = (text or "").strip()
    if not _CHAIN.match(t):
        return None
    return t.replace("?.", ".").split(".")


@dataclass(frozen=True)
class NewExpr:
    callee: list[str]                      # `new a.B(...)` -> ["a", "B"]
    rest: Optional[list[str]] = None       # `new B(...).m.n`  -> ["m", "n"]  (None when nothing follows)


def parse_new(text: str) -> Optional[NewExpr]:
    """`new X(...)` or `new X(...).m` with balanced parentheses; None for anything else (conditionals, calls, ...)."""
    t = (text or "").strip()
    m = _NEW.match(t)
    if not m:
        return None
    i, depth = m.end() - 1, 0
    in_str: Optional[str] = None
    while i < len(t):
        ch = t[i]
        if in_str:
            if ch == "\\":
                i += 1
            elif ch == in_str:
                in_str = None
        elif ch in "'\"`":
            in_str = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                break
        i += 1
    else:
        return None
    callee = m.group(1).split(".")
    tail = t[i + 1:].strip()
    if not tail:
        return NewExpr(callee)
    rest = split_chain("x" + tail) if tail.startswith(("." , "?.")) else None
    return NewExpr(callee, rest[1:]) if rest else None
