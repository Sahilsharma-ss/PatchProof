"""
Matching a stored CSS selector against the elements of a statically known HTML document, with THREE outcomes:

  YES    the selector matches the element in the static DOM
  MAYBE  it matches only if run-time state agrees (:hover, :checked, :focus, :target, :visited, :valid, ...) or the element
         is not decidable from the markup (an attribute value that was clipped)
  NO     it cannot match

and a fourth, UNSUPPORTED, for a pseudo-class this module does not know (the selector then produces no edge: precision over
recall). Nothing here computes styles; matching says "this rule's selector can apply to this element", never "this is its style".

The matcher works on the JSON structure written by the CSS extractor (css_selectors.py): compounds joined by combinators, with
nesting handled through `scope` (the parent rule's selectors): `&` stands for `:is(parent)`, a nested selector without `&` is a
descendant (or child, sibling ...) of the parent.
"""
from __future__ import annotations

import uuid
from typing import Optional

from ..layer import SymbolFacts
from .model import HtmlDoc, attrs_of

YES, MAYBE, NO = 2, 1, 0
UNSUPPORTED = -1

# state or user-interaction dependent: the markup alone cannot decide them
STATE_PSEUDOS = frozenset({
    "hover", "focus", "focus-within", "focus-visible", "active", "visited", "target", "target-within", "checked", "indeterminate",
    "valid", "invalid", "user-valid", "user-invalid", "placeholder-shown", "default", "in-range", "out-of-range", "fullscreen",
    "modal", "open", "popover-open", "picture-in-picture", "playing", "paused", "muted", "autofill", "current", "past", "future",
    "defined", "local-link", "scope", "lang", "dir", "enabled", "disabled", "required", "optional", "read-only", "read-write",
    "blank", "seeking", "buffering", "stalled", "volume-locked", "-webkit-autofill", "link", "any-link", "state",
})
_LIST_PSEUDOS = {"is", "where", "matches", "-webkit-any", "-moz-any"}


def _min(*vals: int) -> int:
    return min(vals)


class Matcher:
    """Matches selectors against the elements of one document."""

    def __init__(self, doc: HtmlDoc, view_symbols: dict):
        self.doc = doc
        self.symbols = view_symbols
        self._attrs: dict[uuid.UUID, dict] = {}
        self._pos: dict[uuid.UUID, tuple[int, int]] = {}           # sibling index among element siblings, of same type
        self.by_class: dict[str, list[SymbolFacts]] = {}
        self.by_tag: dict[str, list[SymbolFacts]] = {}
        for e in doc.elements:
            a = self.a(e)
            for c in a.get("classes", ()):
                self.by_class.setdefault(c, []).append(e)
            self.by_tag.setdefault(a.get("tag", ""), []).append(e)
        self.roots = [e for e in doc.elements if doc.parent.get(e.symbol_id) is None]

    # ------------------------------------------------------------------ element facts
    def a(self, e: SymbolFacts) -> dict:
        v = self._attrs.get(e.symbol_id)
        if v is None:
            v = self._attrs[e.symbol_id] = attrs_of(e)
        return v

    def siblings(self, e: SymbolFacts) -> list[SymbolFacts]:
        p = self.doc.parent.get(e.symbol_id)
        return self.doc.children.get(p.symbol_id, []) if p is not None else self.roots

    # ------------------------------------------------------------------ candidates
    def candidates(self, sel: dict) -> Optional[list[SymbolFacts]]:
        """Elements that could match the subject compound (a superset), or None when every element could."""
        if not sel.get("compounds"):
            return []
        subject = sel["compounds"][-1]
        pools = []
        if subject["ids"]:
            pools.append(self.doc.ids.get(subject["ids"][0], []))
        if subject["classes"]:
            pools.append(self.by_class.get(subject["classes"][0], []))
        if subject["tag"]:
            pools.append(self.by_tag.get(subject["tag"], []))
        if not pools:
            return None
        return min(pools, key=len)

    # ------------------------------------------------------------------ matching
    def match(self, sel: dict, e: SymbolFacts) -> int:
        if sel.get("invalid") or not sel.get("compounds"):
            return UNSUPPORTED
        comps = sel["compounds"]
        scope = sel.get("scope")
        if scope and sel.get("scope_mode") == "descendant":
            comps = [{"scope_ref": scope, "c": None}] + [dict(comps[0], c=comps[0]["c"] or " ")] + comps[1:]
        return self._complex(comps, len(comps) - 1, e, scope if sel.get("scope_mode") == "amp" else None)

    def _complex(self, comps: list[dict], idx: int, e: SymbolFacts, amp_scope) -> int:
        here = self._compound(comps[idx], e, amp_scope)
        if here <= NO:
            return here
        if idx == 0:
            return here
        comb = comps[idx]["c"] or " "
        best = NO
        unsupported = False
        if comb == " ":
            p = self.doc.parent.get(e.symbol_id)
            while p is not None:
                r = self._complex(comps, idx - 1, p, amp_scope)
                if r == UNSUPPORTED:
                    unsupported = True
                best = max(best, r)
                if best == YES:
                    break
                p = self.doc.parent.get(p.symbol_id)
        elif comb == ">":
            p = self.doc.parent.get(e.symbol_id)
            if p is not None:
                r = self._complex(comps, idx - 1, p, amp_scope)
                unsupported, best = r == UNSUPPORTED, max(best, r)
        elif comb in ("+", "~"):
            sibs = self.siblings(e)
            try:
                i = next(k for k, s in enumerate(sibs) if s.symbol_id == e.symbol_id)
            except StopIteration:
                return NO
            prior = sibs[:i]
            for s in (prior[-1:] if comb == "+" else reversed(prior)):
                r = self._complex(comps, idx - 1, s, amp_scope)
                unsupported = unsupported or r == UNSUPPORTED
                best = max(best, r)
                if best == YES:
                    break
        if best <= NO and unsupported:
            return UNSUPPORTED
        return _min(here, best) if best > NO else NO

    def _compound(self, c: dict, e: SymbolFacts, amp_scope) -> int:
        if "scope_ref" in c:
            return self._any(c["scope_ref"], e)
        a = self.a(e)
        result = YES
        if c["tag"] and a.get("tag") != c["tag"]:
            return NO
        for i in c["ids"]:
            if a.get("id") != i:
                return NO
        if c["classes"]:
            have = set(a.get("classes", ()))
            if any(k not in have for k in c["classes"]):
                return NO
        for at in c["attrs"]:
            r = self._attr(at, a)
            if r == NO:
                return NO
            result = min(result, r)
        if c["amp"]:
            if amp_scope is None:
                return MAYBE                       # `&` at the top level (outside any rule) is :scope
            r = self._any(amp_scope, e)
            if r <= NO:
                return r
            result = min(result, r)
        for pc in c["pc"]:
            r = self._pseudo_class(pc, e, a)
            if r <= NO:
                return r
            result = min(result, r)
        return result

    def _any(self, selectors: list[dict], e: SymbolFacts) -> int:
        best, unsupported = NO, False
        for s in selectors:
            r = self.match(s, e)
            if r == UNSUPPORTED:
                unsupported = True
            else:
                best = max(best, r)
        return UNSUPPORTED if best == NO and unsupported else best

    def _attr(self, at: dict, a: dict) -> int:
        attrs = a.get("attrs", {})
        name, op, want = at["n"], at["op"], at["v"]
        if name == "class":
            value = " ".join(a.get("classes", ())) if "class" not in attrs else attrs["class"]
        else:
            if name not in attrs:
                return NO
            value = attrs[name]
        if op is None:
            return YES
        if isinstance(value, str) and value.endswith("…"):
            return MAYBE                           # the stored value was clipped
        v, w = (value.lower(), want.lower()) if at.get("i") else (value, want)
        ok = {"=": v == w, "~=": w in v.split(), "|=": v == w or v.startswith(w + "-"), "^=": bool(w) and v.startswith(w),
              "$=": bool(w) and v.endswith(w), "*=": bool(w) and w in v}.get(op)
        return YES if ok else NO

    # ------------------------------------------------------------------ pseudo-classes
    def _pseudo_class(self, pc: dict, e: SymbolFacts, a: dict) -> int:
        n, arg = pc["n"], pc["a"]
        if n in _LIST_PSEUDOS and isinstance(arg, list):
            return self._any(arg, e)
        if n == "not" and isinstance(arg, list):
            r = self._any(arg, e)
            return UNSUPPORTED if r == UNSUPPORTED else {YES: NO, MAYBE: MAYBE, NO: YES}[r]
        if n == "has" and isinstance(arg, list):
            return self._has(arg, e)
        if n == "root":
            return YES if a.get("tag") == "html" else NO         # a fragment without <html> has no knowable root
        if n == "empty":
            if self.doc.children.get(e.symbol_id) or a.get("text"):
                return NO
            return YES if a.get("void") else MAYBE            # whitespace-only content is not recorded: undecidable
        if n in ("first-child", "last-child", "only-child"):
            sibs = self.siblings(e)
            first, last = sibs[0].symbol_id == e.symbol_id, sibs[-1].symbol_id == e.symbol_id
            return YES if {"first-child": first, "last-child": last, "only-child": first and last}[n] else NO
        if n in ("first-of-type", "last-of-type", "only-of-type"):
            same = [s for s in self.siblings(e) if self.a(s).get("tag") == a.get("tag")]
            first, last = same[0].symbol_id == e.symbol_id, same[-1].symbol_id == e.symbol_id
            return YES if {"first-of-type": first, "last-of-type": last, "only-of-type": first and last}[n] else NO
        if n.startswith("nth-"):
            return self._nth(n, arg, e, a)
        if n in ("link", "any-link"):
            return YES if a.get("tag") in ("a", "area") and "href" in a.get("attrs", {}) else NO
        if n in ("disabled", "enabled", "required", "optional", "read-only", "read-write"):
            return self._form_state(n, a)
        if n == "checked":
            return MAYBE if a.get("tag") in ("input", "option") else NO
        if n in ("host", "host-context", "slotted", "global", "local"):
            return NO if n.startswith("host") or n == "slotted" else UNSUPPORTED
        if n in STATE_PSEUDOS or n.startswith("-"):
            return MAYBE
        return UNSUPPORTED

    def _form_state(self, n: str, a: dict) -> int:
        tag, attrs = a.get("tag"), a.get("attrs", {})
        control = tag in ("input", "select", "textarea", "button", "fieldset", "optgroup", "option")
        if n in ("disabled", "enabled"):
            if not control:
                return NO
            return MAYBE                                           # fieldset[disabled] ancestors and scripts decide
        if n in ("required", "optional"):
            if tag not in ("input", "select", "textarea"):
                return NO
            return YES if ("required" in attrs) == (n == "required") else NO
        if n in ("read-only", "read-write"):
            return MAYBE
        return MAYBE

    def _has(self, rels: list[dict], e: SymbolFacts) -> int:
        best = NO
        for rel in rels:
            comps = rel.get("compounds") or []
            if not comps or rel.get("invalid"):
                continue
            first = comps[0]["c"] or " "
            pool: list[SymbolFacts] = []
            if first == " ":
                pool = self._descendants(e)
            elif first == ">":
                pool = list(self.doc.children.get(e.symbol_id, ()))
            else:
                sibs = self.siblings(e)
                i = next((k for k, s in enumerate(sibs) if s.symbol_id == e.symbol_id), len(sibs))
                pool = sibs[i + 1:i + 2] if first == "+" else sibs[i + 1:]
            for cand in pool:
                best = max(best, self._relative(comps, 0, cand, e))
                if best == YES:
                    return YES
        return best

    def _relative(self, comps: list[dict], idx: int, e: SymbolFacts, anchor: SymbolFacts) -> int:
        """`comps[idx]` matches `e`, and the compounds after it match below / beside `e` (anchored at `anchor`)."""
        here = self._compound(comps[idx], e, None)
        if here <= NO or idx == len(comps) - 1:
            return here
        nxt = comps[idx + 1]["c"] or " "
        if nxt == " ":
            pool = self._descendants(e)
        elif nxt == ">":
            pool = list(self.doc.children.get(e.symbol_id, ()))
        else:
            sibs = self.siblings(e)
            i = next((k for k, s in enumerate(sibs) if s.symbol_id == e.symbol_id), len(sibs))
            pool = sibs[i + 1:i + 2] if nxt == "+" else sibs[i + 1:]
        best = NO
        for cand in pool:
            best = max(best, self._relative(comps, idx + 1, cand, anchor))
            if best == YES:
                break
        return _min(here, best) if best > NO else NO

    def _descendants(self, e: SymbolFacts) -> list[SymbolFacts]:
        out, stack = [], list(self.doc.children.get(e.symbol_id, ()))
        while stack:
            c = stack.pop()
            out.append(c)
            stack.extend(self.doc.children.get(c.symbol_id, ()))
        return out

    def _nth(self, name: str, arg, e: SymbolFacts, a: dict) -> int:
        of = None
        if isinstance(arg, dict):
            of, arg = arg.get("of"), arg.get("nth", "")
        expr = _parse_an_b(arg if isinstance(arg, str) else "")
        if expr is None:
            return UNSUPPORTED
        sibs = self.siblings(e)
        if name in ("nth-of-type", "nth-last-of-type"):
            sibs = [s for s in sibs if self.a(s).get("tag") == a.get("tag")]
        elif of:
            keep = [s for s in sibs if self._any(of, s) == YES]
            if e.symbol_id not in {s.symbol_id for s in keep}:
                return NO
            sibs = keep
        idx = next((k for k, s in enumerate(sibs) if s.symbol_id == e.symbol_id), None)
        if idx is None:
            return NO
        pos = (len(sibs) - idx) if name.endswith("last-child") or name.endswith("last-of-type") else idx + 1
        step, off = expr
        if step == 0:
            return YES if pos == off else NO
        k, rem = divmod(pos - off, step)
        return YES if rem == 0 and k >= 0 else NO


def _parse_an_b(text: str) -> Optional[tuple[int, int]]:
    t = text.strip().lower().replace(" ", "")
    if t == "odd":
        return 2, 1
    if t == "even":
        return 2, 0
    try:
        if "n" not in t:
            return 0, int(t)
        a, _, b = t.partition("n")
        step = {"": 1, "+": 1, "-": -1}.get(a) if a in ("", "+", "-") else int(a)
        return step, int(b) if b else 0
    except ValueError:
        return None
