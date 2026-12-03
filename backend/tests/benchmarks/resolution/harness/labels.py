"""
Hand-written labels live inside the fixture sources as trailing comments. The marker is the language's comment
syntax followed by `=>` (Python `#=>`, a C-like language `//=>`); it comes from the language descriptor.

    call:    load()  #=> load | internal a.py::load exact | tags=a,b
    import:  from a import load  #=> import a:load | internal a.py::load exact
    base:    class D(B, C):  #=> base B | internal a.py::B exact ;; base C | external stdlib collections.OrderedDict
    several: f(); g()  #=> f | ... ;; g | ...

Grammar:  <subject> | <verdict> [| tags=t1,t2] [| gap=E1]
  subject   call: the callee expression text;  import: `import <module>[:<name>]` (relative modules keep their dots);
            base: `base <text>` on the line of the class statement, text exactly as written in the base list
  verdict   internal <path>[::<qualname>][@<line>] <exact|inferred>
            external <builtin|stdlib|third_party> [<dotted path>]
            ambiguous <target>, <target>, ...
            unresolvable <reason>
  gap=EN    the raw reference is known to be missing from the extractor output (extractor gap EN);
            the label states what is true, so the harness reports it separately instead of failing.
Labels never come from resolver output (see README.md).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

VERDICTS = {"internal", "external", "ambiguous", "unresolvable"}
ORIGINS = {"builtin", "stdlib", "third_party"}


@dataclass(frozen=True)
class Target:
    path: str
    qualname: str | None = None
    line: int | None = None

    def matches(self, other: "Target | None") -> bool:
        """`line` is compared only when the label names one (conditional / duplicate definitions)."""
        return (other is not None and self.path == other.path and self.qualname == other.qualname
                and (self.line is None or other.line is None or self.line == other.line))


@dataclass(frozen=True)
class Label:
    fixture: str
    path: str
    line: int
    ref_kind: str                    # "call" | "import"
    key: str                         # callee expression, or module[:name]
    index: int                       # n-th label with the same (path, line, kind, key)
    verdict: str
    targets: tuple[Target, ...] = ()
    tier: str | None = None          # exact | inferred (internal only)
    origin: str | None = None        # external only
    ext_path: str | None = None
    reason: str | None = None        # unresolvable only
    tags: frozenset[str] = field(default_factory=frozenset)
    gap: str | None = None

    @property
    def site(self) -> tuple:
        return (self.path, self.line, self.ref_kind, self.key, self.index)


class LabelError(ValueError):
    pass


_TARGET = re.compile(r"^(?P<path>[^:@\s]+)(?:::(?P<q>[^@\s]+))?(?:@(?P<line>\d+))?$")


def parse_target(text: str) -> Target:
    m = _TARGET.match(text.strip())
    if not m:
        raise LabelError(f"bad target {text!r}")
    return Target(m["path"], m["q"], int(m["line"]) if m["line"] else None)


def _parse_entry(fixture: str, path: str, line: int, entry: str, seen: dict) -> Label:
    fields = [f.strip() for f in entry.split(" | ")]
    if len(fields) < 2:
        raise LabelError(f"{path}:{line}: expected '<subject> | <verdict>' in {entry!r}")
    subject, verdict_text, extras = fields[0], fields[1], fields[2:]
    tags: frozenset[str] = frozenset()
    gap = None
    for extra in extras:
        if extra.startswith("tags="):
            tags = frozenset(t for t in extra[5:].split(",") if t)
        elif extra.startswith("gap="):
            gap = extra[4:]
        else:
            raise LabelError(f"{path}:{line}: unknown field {extra!r}")

    if subject.startswith("import "):
        ref_kind, key = "import", subject[len("import "):].strip()
    elif subject.startswith("base "):
        ref_kind, key = "base", subject[len("base "):].strip()
    else:
        ref_kind, key = "call", subject

    tokens = verdict_text.split()
    verdict = tokens[0]
    if verdict not in VERDICTS:
        raise LabelError(f"{path}:{line}: unknown verdict {verdict!r}")
    kw: dict = {}
    if verdict == "internal":
        if len(tokens) != 3 or tokens[2] not in ("exact", "inferred"):
            raise LabelError(f"{path}:{line}: internal needs '<target> <exact|inferred>'")
        kw = dict(targets=(parse_target(tokens[1]),), tier=tokens[2])
    elif verdict == "external":
        if len(tokens) < 2 or tokens[1] not in ORIGINS:
            raise LabelError(f"{path}:{line}: external needs an origin in {sorted(ORIGINS)}")
        kw = dict(origin=tokens[1], ext_path=tokens[2] if len(tokens) > 2 else None)
    elif verdict == "ambiguous":
        parts = [p for p in " ".join(tokens[1:]).split(",") if p.strip()]
        if len(parts) < 2:
            raise LabelError(f"{path}:{line}: ambiguous needs at least two targets")
        kw = dict(targets=tuple(parse_target(p) for p in parts))
    else:
        if len(tokens) != 2:
            raise LabelError(f"{path}:{line}: unresolvable needs one reason")
        kw = dict(reason=tokens[1])

    k = (path, line, ref_kind, key)
    index = seen.get(k, 0)
    seen[k] = index + 1
    return Label(fixture, path, line, ref_kind, key, index, verdict, tags=tags, gap=gap, **kw)


def parse_fixture_labels(fixture_dir: Path, lang=None) -> list[Label]:
    from .languages import language_of_fixture
    lang = lang or language_of_fixture(fixture_dir)
    mark = lang.comment_marker
    labels: list[Label] = []
    files = sorted(f for ext in lang.extensions for f in fixture_dir.rglob(f"*{ext}"))
    for file in files:
        rel = file.relative_to(fixture_dir).as_posix()
        seen: dict = {}
        for n, text in enumerate(file.read_text(encoding="utf-8").splitlines(), start=1):
            if mark not in text:
                continue
            body = text.split(mark, 1)[1].strip()
            for entry in body.split(" ;; "):
                labels.append(_parse_entry(fixture_dir.name, rel, n, entry.strip(), seen))
    return labels
