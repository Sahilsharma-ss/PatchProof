"""
A CSS selector parser (Selectors Level 4 subset) written as a character scanner, not with regular expressions. It turns the text
of a selector list into plain JSON-compatible structures that the extractor stores and the resolver matches against HTML:

  parse_selector_list("a.b > c, #d") -> [Selector, Selector]      (invalid members come back with `invalid` set)

  Selector = {
    "text": "a.b > c",
    "specificity": [ids, classes+attributes+pseudo-classes, types+pseudo-elements],
    "compounds": [ Compound, ... ]    # left to right
    "pseudo_elements": ["before"],    # of the subject (last) compound, for display
    "nesting": True,                  # the selector contains `&` or starts with a combinator (CSS nesting)
  }
  Compound = {
    "c": None | " " | ">" | "+" | "~"   # combinator joining this compound to the PREVIOUS one (None for the first)
    "tag": "div" | None, "ids": [...], "classes": [...],
    "attrs": [{"n": "data-x", "op": "=", "v": "1", "i": False}],
    "pc": [{"n": "hover", "a": None | "raw" | [Selector, ...]}],     # pseudo-classes; selector-list arguments are parsed
    "pe": ["before"],                                                  # pseudo-elements
    "amp": False                                                       # contains `&`
  }

Specificity follows the specification: `:is()`, `:not()`, `:has()` count their most specific argument, `:where()` counts nothing,
`:nth-child(.. of S)` counts a pseudo-class plus S, a pseudo-element counts as a type. Vendor-prefixed and unknown pseudo-classes
count as a pseudo-class and are kept by name so a matcher can declare itself unable to decide.
"""
from __future__ import annotations

from typing import Any, Optional

SELECTOR_LIST_PSEUDOS = {"is", "where", "not", "has", "matches", "-webkit-any", "-moz-any", "host", "host-context", "slotted",
                         "global", "local"}
MAX_DEPTH = 8


class _Bad(Exception):
    pass


def _ident_start(c: str) -> bool:
    return c.isalpha() or c in "_-" or ord(c) > 127 or c == "\\"


def _ident_char(c: str) -> bool:
    return c.isalnum() or c in "_-" or ord(c) > 127 or c == "\\"


class _Scan:
    def __init__(self, text: str, depth: int = 0):
        self.s, self.i, self.depth = text, 0, depth

    def eof(self) -> bool:
        return self.i >= len(self.s)

    def peek(self, n: int = 0) -> str:
        j = self.i + n
        return self.s[j] if j < len(self.s) else ""

    def skip_ws(self) -> bool:
        start = self.i
        while not self.eof():
            if self.peek().isspace():
                self.i += 1
            elif self.s.startswith("/*", self.i):
                end = self.s.find("*/", self.i + 2)
                self.i = len(self.s) if end < 0 else end + 2
            else:
                break
        return self.i > start

    def ident(self) -> str:
        out = []
        if self.eof() or not _ident_start(self.peek()):
            raise _Bad("identifier expected")
        while not self.eof() and _ident_char(self.peek()):
            if self.peek() == "\\":
                self.i += 1
                if self.eof():
                    break
                out.append(self.peek())
                self.i += 1
            else:
                out.append(self.peek())
                self.i += 1
        return "".join(out)

    def string(self) -> str:
        q = self.peek()
        self.i += 1
        out = []
        while not self.eof() and self.peek() != q:
            if self.peek() == "\\" and self.i + 1 < len(self.s):
                self.i += 1
            out.append(self.peek())
            self.i += 1
        if self.eof():
            raise _Bad("unterminated string")
        self.i += 1
        return "".join(out)

    def balanced(self) -> str:
        """Text up to the matching ')' (the '(' is already consumed); strings and nested parentheses respected."""
        depth, start = 1, self.i
        while not self.eof():
            c = self.peek()
            if c in "\"'":
                self.string()
                continue
            if c == "\\":
                self.i += 2
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    text = self.s[start:self.i]
                    self.i += 1
                    return text
            self.i += 1
        raise _Bad("unbalanced parentheses")


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split on `sep` outside (), [] and strings."""
    parts, depth, cur, i = [], 0, [], 0
    while i < len(text):
        c = text[i]
        if c in "\"'":
            q = c
            cur.append(c)
            i += 1
            while i < len(text) and text[i] != q:
                if text[i] == "\\" and i + 1 < len(text):
                    cur.append(text[i])
                    i += 1
                cur.append(text[i])
                i += 1
            if i < len(text):
                cur.append(text[i])
                i += 1
            continue
        if c == "\\" and i + 1 < len(text):
            cur.append(text[i:i + 2])
            i += 2
            continue
        if c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        if c == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def parse_selector_list(text: str, depth: int = 0) -> list[dict]:
    out = []
    for part in split_top_level(text):
        part = part.strip()
        if not part:
            continue
        out.append(parse_selector(part, depth))
    return out


def parse_selector(text: str, depth: int = 0) -> dict:
    sel: dict[str, Any] = {"text": text, "specificity": [0, 0, 0], "compounds": [], "nesting": False}
    try:
        _complex(_Scan(text, depth), sel)
    except _Bad as exc:
        sel["invalid"] = str(exc)
        sel["compounds"] = []
        sel["specificity"] = [0, 0, 0]
    return sel


def _complex(sc: _Scan, sel: dict) -> None:
    spec = [0, 0, 0]
    compounds: list[dict] = []
    pending: Optional[str] = None
    sc.skip_ws()
    if sc.peek() in ">+~":                            # relative selector (nesting, :has()): leading combinator
        pending = sc.peek()
        sc.i += 1
        sel["nesting"] = True
        sc.skip_ws()
    while not sc.eof():
        comp = _compound(sc, spec, sel)
        comp["c"] = pending if compounds or pending else None
        compounds.append(comp)
        pending = None
        ws = sc.skip_ws()
        if sc.eof():
            break
        if sc.peek() in ">+~":
            pending = sc.peek()
            sc.i += 1
            if pending == ">" and sc.s.startswith(">>", sc.i - 1):
                sc.i += 1
                pending = " "                          # `>>>` (shadow-piercing) is treated as descendant
            sc.skip_ws()
        elif ws:
            pending = " "
        else:
            raise _Bad(f"unexpected {sc.peek()!r}")
        if sc.eof():
            raise _Bad("dangling combinator")
    if not compounds:
        raise _Bad("empty selector")
    sel["compounds"] = compounds
    sel["specificity"] = spec
    subject = compounds[-1]
    if subject["pe"]:
        sel["pseudo_elements"] = list(subject["pe"])
    if any(c["amp"] for c in compounds):
        sel["nesting"] = True


def _compound(sc: _Scan, spec: list, sel: dict) -> dict:
    comp: dict[str, Any] = {"c": None, "tag": None, "ids": [], "classes": [], "attrs": [], "pc": [], "pe": [], "amp": False}
    seen = False
    # optional type selector, `*`, or namespace prefix (`svg|a`, `*|a`, `|a`)
    if sc.peek() == "*" or _ident_start(sc.peek()) or sc.peek() == "|":
        if sc.peek() == "*":
            sc.i += 1
            name = "*"
        elif sc.peek() == "|":
            name = ""
        else:
            name = sc.ident()
        if sc.peek() == "|" and sc.peek(1) != "=":
            sc.i += 1
            name = "*" if sc.peek() == "*" else ""
            if sc.peek() == "*":
                sc.i += 1
            else:
                name = sc.ident()
        if name and name != "*":
            comp["tag"] = name.lower()
            spec[2] += 1
        seen = True
    while not sc.eof():
        c = sc.peek()
        if c == "#":
            sc.i += 1
            comp["ids"].append(sc.ident())
            spec[0] += 1
        elif c == ".":
            sc.i += 1
            comp["classes"].append(sc.ident())
            spec[1] += 1
        elif c == "[":
            sc.i += 1
            comp["attrs"].append(_attribute(sc))
            spec[1] += 1
        elif c == "&":
            sc.i += 1
            comp["amp"] = True
        elif c == ":":
            _pseudo(sc, comp, spec, sel)
        else:
            break
        seen = True
    if not seen:
        raise _Bad(f"unexpected {sc.peek()!r}" if not sc.eof() else "empty compound")
    return comp


def _attribute(sc: _Scan) -> dict:
    sc.skip_ws()
    name = sc.ident()
    if sc.peek() == "|" and sc.peek(1) != "=":
        sc.i += 1
        name = sc.ident()
    sc.skip_ws()
    attr: dict[str, Any] = {"n": name.lower(), "op": None, "v": None, "i": False}
    if sc.peek() == "]":
        sc.i += 1
        return attr
    op = sc.peek()
    if op in "~|^$*":
        sc.i += 1
        op += sc.peek()
    if op[-1:] != "=":
        raise _Bad("attribute operator expected")
    sc.i += 1
    attr["op"] = op
    sc.skip_ws()
    attr["v"] = sc.string() if sc.peek() in "\"'" else sc.ident() if _ident_start(sc.peek()) else _number_like(sc)
    sc.skip_ws()
    if sc.peek() in "iIsS" and sc.peek():
        attr["i"] = sc.peek().lower() == "i"
        sc.i += 1
        sc.skip_ws()
    if sc.peek() != "]":
        raise _Bad("']' expected")
    sc.i += 1
    return attr


def _number_like(sc: _Scan) -> str:
    start = sc.i
    while not sc.eof() and sc.peek() not in "] \t\n":
        sc.i += 1
    if sc.i == start:
        raise _Bad("attribute value expected")
    return sc.s[start:sc.i]


def _pseudo(sc: _Scan, comp: dict, spec: list, sel: dict) -> None:
    sc.i += 1
    element = sc.peek() == ":"
    if element:
        sc.i += 1
    name = sc.ident().lower()
    arg: Any = None
    if sc.peek() == "(":
        sc.i += 1
        raw = sc.balanced()
        if sc.depth >= MAX_DEPTH:
            raise _Bad("selector nesting too deep")
        if name in SELECTOR_LIST_PSEUDOS:
            arg = parse_selector_list(raw, sc.depth + 1)
        elif name.startswith("nth-"):
            arg = raw.strip()
            if " of " in arg.lower():
                head, _, tail = arg.lower().partition(" of ")
                arg = {"nth": arg[:len(head)].strip(), "of": parse_selector_list(arg[len(head) + 4:], sc.depth + 1)}
        else:
            arg = raw.strip()
    if element or name in ("before", "after", "first-line", "first-letter"):        # legacy single-colon pseudo-elements
        comp["pe"].append(name)
        spec[2] += 1
        return
    comp["pc"].append({"n": name, "a": arg})
    if name == "where":
        return
    if name in ("is", "not", "has", "matches", "-webkit-any", "-moz-any") and isinstance(arg, list):
        best = max((s["specificity"] for s in arg if not s.get("invalid")), default=[0, 0, 0])
        spec[0] += best[0]
        spec[1] += best[1]
        spec[2] += best[2]
        return
    spec[1] += 1
    if isinstance(arg, dict) and arg.get("of"):
        best = max((s["specificity"] for s in arg["of"] if not s.get("invalid")), default=[0, 0, 0])
        spec[0] += best[0]
        spec[1] += best[1]
        spec[2] += best[2]


def selector_parts_summary(sel: dict) -> dict:
    """Flat lists for display and search: every id, class, tag, attribute, pseudo-class and pseudo-element of a selector."""
    tags, ids, classes, attrs, pcs, pes, combs = [], [], [], [], [], [], []
    for c in sel.get("compounds", ()):
        if c["tag"]:
            tags.append(c["tag"])
        ids += c["ids"]
        classes += c["classes"]
        attrs += [a["n"] for a in c["attrs"]]
        pcs += [p["n"] for p in c["pc"]]
        pes += c["pe"]
        if c["c"]:
            combs.append(c["c"])
    return {k: v for k, v in dict(tags=tags, ids=ids, classes=classes, attrs=attrs, pseudo_classes=pcs, pseudo_elements=pes,
                                  combinators=combs).items() if v}
