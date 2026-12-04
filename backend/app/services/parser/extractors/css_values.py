"""
A scanner for CSS declaration VALUES (character-level, strings, comments, `url()` and nested functions respected). It finds the
things a stylesheet depends on and nothing else:

  var_uses(value)        every `var(--name[, fallback])`, including those inside fallbacks and other functions
  urls(value)            every `url(...)` and every string of `image-set()` / `src()`
  animation_names(prop, value)   the names `animation` / `animation-name` may refer to, and whether any layer is dynamic
  font_families(value)   the family names of a `font-family` list (generic families excluded)
  src_entries(value)     the `url(...) format(...)` / `local(...)` entries of an @font-face `src`

Offsets are character offsets into `value`; callers convert them to line and column.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .css_selectors import split_top_level

ANIMATION_KEYWORDS = frozenset({
    "none", "initial", "inherit", "unset", "revert", "revert-layer",
    "ease", "ease-in", "ease-out", "ease-in-out", "linear", "step-start", "step-end",
    "normal", "reverse", "alternate", "alternate-reverse", "infinite",
    "forwards", "backwards", "both", "running", "paused", "auto",
})
GENERIC_FAMILIES = frozenset({"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "ui-serif", "ui-sans-serif",
                              "ui-monospace", "ui-rounded", "emoji", "math", "fangsong", "inherit", "initial", "unset", "revert",
                              "revert-layer"})


@dataclass(frozen=True)
class VarUse:
    name: str
    offset: int
    fallback: Optional[str]


@dataclass(frozen=True)
class UrlUse:
    url: str
    offset: int
    function: str            # url | image-set | src


def _skip_string(v: str, i: int) -> int:
    q = v[i]
    i += 1
    while i < len(v) and v[i] != q:
        i += 2 if v[i] == "\\" else 1
    return min(i + 1, len(v))


def _skip_comment(v: str, i: int) -> int:
    end = v.find("*/", i + 2)
    return len(v) if end < 0 else end + 2


def _matching_paren(v: str, i: int) -> int:
    """Index of the ')' closing the '(' at `i` (or len(v))."""
    depth = 0
    while i < len(v):
        c = v[i]
        if c in "\"'":
            i = _skip_string(v, i)
            continue
        if v.startswith("/*", i):
            i = _skip_comment(v, i)
            continue
        if c == "\\":
            i += 2
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(v)


def functions(v: str, base: int = 0):
    """Yield (name_lower, args_text, offset_of_name, offset_of_args) for every function call at any depth."""
    i = 0
    while i < len(v):
        c = v[i]
        if c in "\"'":
            i = _skip_string(v, i)
            continue
        if v.startswith("/*", i):
            i = _skip_comment(v, i)
            continue
        if c == "\\":
            i += 2
            continue
        if c.isalpha() or c in "_-":
            j = i
            while j < len(v) and (v[j].isalnum() or v[j] in "_-" or ord(v[j]) > 127):
                j += 1
            if j < len(v) and v[j] == "(":
                end = _matching_paren(v, j)
                name = v[i:j].lower()
                args = v[j + 1:end]
                yield name, args, base + i, base + j + 1
                if name != "url":
                    yield from functions(args, base + j + 1)
                i = end + 1
                continue
            i = j
            continue
        i += 1


def var_uses(value: str) -> list[VarUse]:
    out = []
    for name, args, off, args_off in functions(value):
        if name != "var":
            continue
        head, comma, tail = args.partition(",")
        ident = head.strip()
        if ident.startswith("--"):
            lead = len(head) - len(head.lstrip())
            out.append(VarUse(ident, args_off + lead, tail.strip() if comma else None))
    return sorted(out, key=lambda u: u.offset)


def _unquote(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] in "\"'" and raw[-1] == raw[0]:
        return raw[1:-1].replace("\\" + raw[0], raw[0])
    return raw


def urls(value: str) -> list[UrlUse]:
    out = []
    for name, args, off, args_off in functions(value):
        if name == "url":
            lead = len(args) - len(args.lstrip())
            out.append(UrlUse(_unquote(args), args_off + lead, "url"))
        elif name in ("image-set", "-webkit-image-set", "src"):
            i = 0
            while i < len(args):
                if args[i] in "\"'":
                    end = _skip_string(args, i)
                    out.append(UrlUse(_unquote(args[i:end]), args_off + i, name if name == "src" else "image-set"))
                    i = end
                else:
                    i += 1
    return sorted(out, key=lambda u: u.offset)


def _tokens_outside_functions(layer: str) -> list[tuple[str, int]]:
    """Whitespace-separated top-level tokens of one comma layer, as (text, offset); functions and strings are single tokens."""
    out, i = [], 0
    while i < len(layer):
        if layer[i].isspace():
            i += 1
            continue
        start = i
        while i < len(layer) and not layer[i].isspace():
            if layer[i] in "\"'":
                i = _skip_string(layer, i)
                continue
            if layer[i] == "(":
                i = _matching_paren(layer, i) + 1
                continue
            i += 1
        out.append((layer[start:i], start))
    return out


def _is_time_or_number(tok: str) -> bool:
    t = tok.lower()
    for suffix in ("ms", "s", "%"):
        if t.endswith(suffix) and _is_number(t[:-len(suffix)]):
            return True
    return _is_number(t)


def _is_number(t: str) -> bool:
    try:
        float(t)
        return True
    except ValueError:
        return False


def animation_names(prop: str, value: str) -> tuple[list[tuple[str, int]], list[int]]:
    """
    ([(name, offset)], [offsets of layers whose name is dynamic]). For `animation-name` every identifier or string of the list is a
    name; for the `animation` shorthand the name is the one token of a layer that is not a number, time, easing or other keyword
    (CSS allows it in any position). A layer with `var()` or `env()` where a name could be is reported as dynamic.
    """
    names: list[tuple[str, int]] = []
    dynamic: list[int] = []
    pos = 0
    for layer in split_top_level(value):
        offset = pos
        pos += len(layer) + 1
        toks = _tokens_outside_functions(layer)
        if prop == "animation-name":
            for tok, off in toks:
                if "(" in tok:
                    dynamic.append(offset + off)
                elif tok.lower() not in ANIMATION_KEYWORDS:
                    names.append((_unquote(tok), offset + off))
            continue
        candidates = []
        has_function = False
        for tok, off in toks:
            low = tok.lower()
            if "(" in tok:
                if low.startswith(("cubic-bezier(", "steps(", "linear(")):
                    continue
                has_function = True
                continue
            if low in ANIMATION_KEYWORDS or _is_time_or_number(low):
                continue
            candidates.append((_unquote(tok), offset + off))
        if len(candidates) == 1:
            names.append(candidates[0])
        elif len(candidates) > 1:
            names.append(candidates[0])                    # first non-keyword is the name; extras are invalid CSS anyway
        elif has_function and not candidates:
            dynamic.append(offset)
    return names, dynamic


def font_families(value: str) -> list[tuple[str, int, bool]]:
    """[(family, offset, quoted)] of a `font-family` list, generic families and CSS-wide keywords excluded."""
    out, pos = [], 0
    for part in split_top_level(value):
        offset = pos
        pos += len(part) + 1
        text = part.strip()
        if not text or "(" in text:
            continue
        lead = len(part) - len(part.lstrip())
        if text[0] in "\"'":
            out.append((_unquote(text), offset + lead, True))
        elif text.lower() not in GENERIC_FAMILIES:
            out.append((" ".join(text.split()), offset + lead, False))
    return out


def src_entries(value: str) -> list[dict]:
    """The comma-separated entries of an @font-face `src`: {"url": ..., "format": ..., "tech": ...} or {"local": name}."""
    out = []
    for part in split_top_level(value):
        entry: dict = {}
        for name, args, off, _ in functions(part):
            if name == "url":
                entry["url"] = _unquote(args)
            elif name == "local":
                entry["local"] = _unquote(args)
            elif name == "format":
                entry["format"] = _unquote(args)
            elif name == "tech":
                entry["tech"] = _unquote(args)
        if entry:
            out.append(entry)
    return out
