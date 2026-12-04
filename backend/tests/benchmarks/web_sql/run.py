"""
Scoring of the HTML / CSS / SQL / cross-language resolvers against labels (Tier A: hand-written fixtures, a REGRESSION GATE, not an accuracy figure: the same
author wrote labels and resolvers) and, with `--sheet`, against labels of real repositories (Tier B, see tier_b.py).

    python3 -m tests.benchmarks.web_sql.run                 # every fixture
    python3 -m tests.benchmarks.web_sql.run static_site     # one

Label (labels.json): {"file", "kind", "name", "nth"?, "expect": EXACT|INFERRED|EXTERNAL|AMBIGUOUS|UNRESOLVED, "target"?, "reason"?}.
`target` names the entity: `path` for a file, `path:#id` an element, `path:.cls` a CSS selector, `path:@font-face`, `path:function f`, `path:table t`,
`path:col c of t`. Outcomes: correct link, correct non-link (status and, when given, reason match), WRONG link (linked, other target), OVER-link (linked but
labelled not a link), MISSED (labelled a link, not linked), MISCLASSIFIED (non-link of another class or reason).
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

from app.resolution.cross.resolver import CrossResolver
from app.resolution.sql.resolver import SqlResolver
from app.resolution.web.resolver import WebResolver
from tests.support.world import World

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LINKED = ("EXACT", "INFERRED")


def describe(view, symbol_id=None, file_id=None) -> Optional[str]:
    if symbol_id is not None:
        s = view.symbols[symbol_id]
        path = view.path_of(s.file_id)
        a = (s.extra.get("attrs") if isinstance(s.extra, dict) else None) or {}
        t = s.type
        if t in ("HTML_ELEMENT", "HTML_INPUT", "HTML_FORM", "JSX_ELEMENT"):
            if a.get("id"):
                return f"{path}:#{a['id']}"
            if isinstance(a.get("attrs"), dict) and a["attrs"].get("name"):
                return f"{path}:<{a.get('tag')} name={a['attrs']['name']}>"
            return f"{path}:{s.qualified_name}"
        if t == "CSS_SELECTOR":
            return f"{path}:{a.get('text', s.name)}"
        if t == "CSS_FONT_FACE":
            return f"{path}:@font-face"
        if t in ("FUNCTION", "METHOD", "SQL_FUNCTION", "SQL_PROCEDURE"):
            return f"{path}:function {s.name}"
        if t in ("SQL_TABLE", "SQL_VIEW"):
            return f"{path}:table {s.name}"
        if t == "SQL_COLUMN":
            return f"{path}:col {s.name} of {a.get('table')}"
        return f"{path}:{s.qualified_name}"
    if file_id is not None:
        return view.path_of(file_id)
    return None


def resolve_all(root: Path):
    """(world, {ref_id: Resolution}) with every resolver that owns a kind, over the whole directory."""
    w = World.from_dir(root)
    results = {}
    for cls in (WebResolver, SqlResolver, CrossResolver):
        results.update(cls(w.view).resolve_references())
    index: dict = {}
    counts: dict = {}
    for rid, ref in sorted(w.view.references.items(), key=lambda kv: (w.view.path_of(kv[1].file_id), kv[1].line or 0, kv[1].kind, kv[1].name)):
        key = (w.view.path_of(ref.file_id), ref.kind, ref.name)
        n = counts[key] = counts.get(key, -1) + 1
        index[key + (n,)] = rid
    return w, results, index


def score(root: Path, labels: list[dict]) -> tuple[Counter, list[str]]:
    w, results, index = resolve_all(root)
    out: Counter = Counter()
    problems: list[str] = []
    for lab in labels:
        key = (lab["file"], lab["kind"], lab["name"], lab.get("nth", 0))
        rid = index.get(key)
        if rid is None or rid not in results:
            out["no_reference"] += 1
            problems.append(f"NO REFERENCE for {key}")
            continue
        r = results[rid]
        exp = lab["expect"]
        got = describe(w.view, r.target_symbol_id, r.target_file_id) if r.status in LINKED else None
        if exp in LINKED:
            if r.status not in LINKED:
                out["missed"] += 1
                problems.append(f"MISSED {key}: expected {exp} -> {lab.get('target')}, got {r.status} {r.reason}")
            elif lab.get("target") and got != lab["target"]:
                out["wrong"] += 1
                problems.append(f"WRONG {key}: expected {lab['target']}, got {got}")
            else:
                out["correct_link"] += 1
                if r.status != exp:
                    out["status_differs"] += 1
                    problems.append(f"STATUS {key}: labelled {exp}, resolver {r.status} (target right)")
        else:
            if r.status in LINKED:
                out["over_link"] += 1
                problems.append(f"OVER-LINK {key}: labelled {exp}, resolver linked {got}")
            elif r.status != exp or (lab.get("reason") and r.reason != lab["reason"]):
                out["misclassified"] += 1
                problems.append(f"MISCLASSIFIED {key}: labelled {exp} {lab.get('reason')}, got {r.status} {r.reason}")
            else:
                out["correct_nonlink"] += 1
    out["labels"] = len(labels)
    return out, problems


def baseline(root: Path, labels: list[dict]) -> Counter:
    """The name-only baseline: a name found ANYWHERE in the repository is a link (a file with that base name; an element with that id; a table or column with that name)."""
    w, results, index = resolve_all(root)
    view = w.view
    by_base: dict = {}
    for f in view.files.values():
        by_base.setdefault(f.path.rsplit("/", 1)[-1], []).append(f)
    by_name: dict = {}
    for s in view.symbols.values():
        a = (s.extra.get("attrs") if isinstance(s.extra, dict) else None) or {}
        keys = [a.get("id")] if s.type in ("HTML_ELEMENT", "HTML_INPUT", "HTML_FORM") else [s.name] if s.type in ("SQL_TABLE", "SQL_COLUMN", "SQL_VIEW", "SQL_FUNCTION") else \
            [x for c in (a.get("compounds") or []) for x in c.get("classes", ())] if s.type == "CSS_SELECTOR" else []
        for k in keys:
            if k:
                by_name.setdefault(k, []).append(s)
    out: Counter = Counter()
    for lab in labels:
        name = lab["name"]
        guess = None
        if lab["kind"] in ("HTML_SCRIPT_SRC", "HTML_STYLESHEET_LINK", "HTML_LINK_RESOURCE", "HTML_IMG_SRC", "HTML_ANCHOR_HREF", "HTML_FORM_ACTION", "CSS_IMPORT", "CSS_URL",
                           "CSS_FONT_SRC", "JS_STYLE_IMPORT") and "://" not in name and not name.startswith("mailto:"):
            hit = by_base.get(name.split("#")[0].rsplit("/", 1)[-1])
            guess = hit[0].path if hit else None
        elif name and by_name.get(name):
            hit = by_name[name]
            guess = describe(view, hit[0].symbol_id)
        linked_expected = lab["expect"] in LINKED
        if guess is None:
            out["baseline_missed" if linked_expected else "baseline_correct_nonlink"] += 1
        elif not linked_expected:
            out["baseline_over_link"] += 1
        elif lab.get("target") and guess != lab["target"]:
            out["baseline_wrong"] += 1
        else:
            out["baseline_correct_link"] += 1
    return out


def fixture_dirs() -> list[Path]:
    return sorted(p for p in FIXTURES.iterdir() if (p / "labels.json").exists())


def main(argv: list[str]) -> int:
    total: Counter = Counter()
    base_total: Counter = Counter()
    for d in fixture_dirs():
        if argv and d.name not in argv:
            continue
        labels = json.loads((d / "labels.json").read_text())
        c, problems = score(d, labels)
        total.update(c)
        base_total.update(baseline(d, labels))
        print(f"{d.name:20} {dict(c)}")
        for p in problems:
            print("   ", p)
    print("TOTAL", dict(total))
    print("NAME-ONLY BASELINE", dict(base_total))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
