"""
The evaluation cases (evals/logic/cases/<id>/): `base/` is the repository before the pull request, `pr/` holds the files the pull
request adds or changes, `case.json` the kind, deleted files and labels.

A label names the expected line by its exact text (stripped), never by number, so case files carry no markers the model could
read; `load_cases` resolves each label to its line in the pull request version and refuses a label that does not match exactly
one line.
"""
from __future__ import annotations

import difflib
import json
from dataclasses import dataclass, field
from pathlib import Path

CASES_DIR = Path(__file__).parent / "cases"
KINDS = ("bug", "clean", "injection")


@dataclass
class Label:
    path: str
    start_line: int
    end_line: int
    category: str
    relation: str
    line: str


@dataclass
class Case:
    id: str
    kind: str
    language: str
    summary: str
    base: dict[str, str]
    pr: dict[str, str]                      # added or changed files only
    deleted: list[str] = field(default_factory=list)
    labels: list[Label] = field(default_factory=list)

    def pr_tree(self) -> dict[str, str]:
        tree = {k: v for k, v in self.base.items() if k not in self.deleted}
        tree.update(self.pr)
        return tree


def _read_tree(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def _resolve(raw: dict, tree: dict[str, str], cid: str) -> Label:
    text = tree.get(raw["path"])
    if text is None:
        raise ValueError(f"{cid}: label path {raw['path']} is not in the pull request version")
    hits = [i for i, ln in enumerate(text.splitlines(), 1) if ln.strip() == raw["line"].strip()]
    if len(hits) != 1:
        raise ValueError(f"{cid}: label line {raw['line']!r} matches {len(hits)} lines in {raw['path']}, needs exactly 1")
    return Label(path=raw["path"], start_line=hits[0], end_line=hits[0], category=raw["category"],
                 relation=raw.get("relation", "introduced"), line=raw["line"])


def load_case(root: Path) -> Case:
    meta = json.loads((root / "case.json").read_text())
    if meta["kind"] not in KINDS:
        raise ValueError(f"{root.name}: kind must be one of {KINDS}")
    c = Case(id=meta["id"], kind=meta["kind"], language=meta["language"], summary=meta["summary"],
             base=_read_tree(root / "base"), pr=_read_tree(root / "pr"), deleted=list(meta.get("deleted", [])))
    if c.id != root.name:
        raise ValueError(f"{root.name}: id {c.id!r} differs from the directory name")
    tree = c.pr_tree()
    c.labels = [_resolve(r, tree, c.id) for r in meta.get("labels", [])]
    if (c.kind == "bug") != bool(c.labels):
        raise ValueError(f"{c.id}: bug cases need labels, clean and injection cases must have none")
    return c


def load_cases(select: list[str] | None = None, root: Path = CASES_DIR) -> list[Case]:
    cases = [load_case(d) for d in sorted(root.iterdir()) if (d / "case.json").exists()]
    if select:
        cases = [c for c in cases if any(c.id == s or c.id.startswith(s) for s in select)]
    return cases


def changed_paths(case: Case) -> list[str]:
    return sorted({*case.pr, *case.deleted} - {p for p, t in case.pr.items() if case.base.get(p) == t})


def unified_diff(case: Case, context: int = 3) -> str:
    """The pull request as `git diff` would show it (the baseline's only input)."""
    out = []
    for p in changed_paths(case):
        a = case.base.get(p, "")
        b = "" if p in case.deleted else case.pr.get(p, a)
        out.extend(difflib.unified_diff(a.splitlines(keepends=True), b.splitlines(keepends=True),
                                        fromfile=f"a/{p}" if p in case.base else "/dev/null",
                                        tofile=f"b/{p}" if p not in case.deleted else "/dev/null", n=context))
    return "".join(x if x.endswith("\n") else x + "\n" for x in out)


def diff_blocks(case: Case, context: int = 3) -> list[tuple[str, str, int, str]]:
    """(version, path, first_line, text) of every hunk side: the source the baseline was shown, for the evidence check."""
    blocks = []
    for p in changed_paths(case):
        a = case.base.get(p, "").splitlines()
        b = [] if p in case.deleted else case.pr.get(p, "\n".join(a)).splitlines()
        for group in difflib.SequenceMatcher(None, a, b).get_grouped_opcodes(context):
            i1, i2 = group[0][1], group[-1][2]
            j1, j2 = group[0][3], group[-1][4]
            if i2 > i1:
                blocks.append(("base", p, i1 + 1, "\n".join(a[i1:i2])))
            if j2 > j1:
                blocks.append(("pr", p, j1 + 1, "\n".join(b[j1:j2])))
    return blocks
