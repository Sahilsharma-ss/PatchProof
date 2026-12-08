"""The Java expression shapes a resolver reads from stored text: literals, names, `this`/`super`, `new T(...)`, casts,
parentheses, field access, calls, array indexing. Anything else is not guessed at (the caller gets None)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_NUM = re.compile(r"(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|\d[\d_]*\.?[\d_]*(?:[eE][+-]?\d+)?)[lLfFdD]?")
_TYPEISH = re.compile(r"^[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*(?:<.*>)?(?:\s*\[\s*\])*$")


@dataclass(frozen=True)
class Step:
    kind: str            # name | this | super | lit | new | newarray | cast | paren | call | field | index
    text: str = ""       # name / field / call name / type text / literal type / inner expression
    args: tuple[str, ...] = ()
    nargs: int = 0


def balanced(text: str, i: int, open_: str, close: str) -> int:
    """Index of the bracket closing the one at `i`, ignoring brackets in strings; -1 when unbalanced."""
    depth, quote = 0, None
    j = i
    while j < len(text):
        ch = text[j]
        if quote:
            if ch == "\\":
                j += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == open_:
            depth += 1
        elif ch == close:
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return -1


def split_args(inner: str) -> tuple[str, ...]:
    out, depth, cur, quote = [], 0, [], None
    for ch in inner:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "([{<":
            depth += 1 if ch != "<" else 0
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    last = "".join(cur).strip()
    if last or out:
        out.append(last)
    return tuple(out)


def parse(text: str) -> Optional[list[Step]]:
    t = (text or "").strip()
    if not t:
        return None
    steps: list[Step] = []
    i = 0
    head = _primary(t, i)
    if head is None:
        return None
    step, i = head
    steps.append(step)
    while i < len(t):
        while i < len(t) and t[i] == " ":
            i += 1
        if i >= len(t):
            break
        if t[i] == ".":
            m = _IDENT.match(t, i + 1)
            if not m:
                return None
            j = m.end()
            if j < len(t) and t[j] == "(":
                end = balanced(t, j, "(", ")")
                if end < 0:
                    return None
                args = split_args(t[j + 1:end])
                steps.append(Step("call", m.group(0), args, len(args)))
                i = end + 1
            else:
                steps.append(Step("field", m.group(0)))
                i = j
        elif t[i] == "[":
            end = balanced(t, i, "[", "]")
            if end < 0:
                return None
            steps.append(Step("index", t[i + 1:end]))
            i = end + 1
        else:
            return None
    return steps


def _primary(t: str, i: int) -> Optional[tuple[Step, int]]:
    c = t[i]
    if c == '"':
        j = i + 1
        while j < len(t) and t[j] != '"':
            j += 2 if t[j] == "\\" else 1
        return Step("lit", "String"), j + 1
    if c == "'":
        j = i + 1
        while j < len(t) and t[j] != "'":
            j += 2 if t[j] == "\\" else 1
        return Step("lit", "char"), j + 1
    m = _NUM.match(t, i)
    if m and (c.isdigit()):
        s = m.group(0)
        kind = "long" if s[-1] in "lL" else "float" if s[-1] in "fF" and not s.lower().startswith("0x") else \
            "double" if ("." in s or s[-1] in "dD" or ("e" in s.lower() and not s.lower().startswith("0x"))) else "int"
        return Step("lit", kind), m.end()
    if c == "(":
        end = balanced(t, i, "(", ")")
        if end < 0:
            return None
        inner = t[i + 1:end].strip()
        rest = t[end + 1:].lstrip()
        if _TYPEISH.match(inner) and rest and (rest[0].isalpha() or rest[0] in "(\"'_$") and not rest.startswith(("instanceof",)):
            operand = parse(rest)
            if operand is not None:
                # a cast binds tighter than what follows: `(T) x.m()` is `(T)(x.m())`; the caller sees the cast type only
                return Step("cast", inner), len(t)
        return Step("paren", inner), end + 1
    m = _IDENT.match(t, i)
    if not m:
        return None
    word = m.group(0)
    j = m.end()
    if word in ("true", "false"):
        return Step("lit", "boolean"), j
    if word == "null":
        return Step("lit", "null"), j
    if word in ("this", "super"):
        if j < len(t) and t[j] == "(":                       # this(...) / super(...) constructor calls are call rows of their own
            return None
        return Step(word), j
    if word == "new":
        k = j
        while k < len(t) and t[k] == " ":
            k += 1
        # the type: up to the first `(` or `[` outside generics
        depth, p = 0, k
        while p < len(t) and not (depth == 0 and t[p] in "(["):
            depth += (t[p] == "<") - (t[p] == ">")
            p += 1
        type_text = t[k:p].strip()
        if p < len(t) and t[p] == "[":
            q = p
            while q < len(t) and t[q] == "[":
                e = balanced(t, q, "[", "]")
                if e < 0:
                    return None
                q = e + 1
            return Step("newarray", type_text), q
        if p >= len(t):
            return None
        end = balanced(t, p, "(", ")")
        if end < 0:
            return None
        args = split_args(t[p + 1:end])
        q = end + 1
        while q < len(t) and t[q] == " ":
            q += 1
        if q < len(t) and t[q] == "{":                       # anonymous class body
            e = balanced(t, q, "{", "}")
            if e < 0:
                return None
            q = e + 1
        return Step("new", type_text, args, len(args)), q
    if j < len(t) and t[j] == "(":
        end = balanced(t, j, "(", ")")
        if end < 0:
            return None
        args = split_args(t[j + 1:end])
        return Step("call", word, args, len(args)), end + 1   # an unqualified call used as a primary (`foo().bar`)
    return Step("name", word), j
