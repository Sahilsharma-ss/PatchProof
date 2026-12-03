"""
Consistency checks between labels and the extractor output. These never involve a resolver:
they catch typos in labels, unlabelled references, and labels pointing at things that do not exist.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .labels import Label
from .raw import FixtureFacts


@dataclass
class Report:
    problems: list[str] = field(default_factory=list)
    missing_raw: list[Label] = field(default_factory=list)       # labelled gap=EN, no raw reference exists

    @property
    def ok(self) -> bool:
        return not self.problems


def validate(facts: FixtureFacts, labels: list[Label]) -> Report:
    rep = Report()
    raw_ids = {s.id for s in facts.sites}
    label_ids = {l.site for l in labels}
    by_symbol: dict = {}
    for s in facts.symbols:
        by_symbol.setdefault((s.path, s.qualname), []).append(s.start_line)

    for l in labels:
        if l.site not in raw_ids:
            if l.gap:
                rep.missing_raw.append(l)
            else:
                rep.problems.append(f"label without a raw reference: {l.site}")
        elif l.gap:
            rep.problems.append(f"gap={l.gap} label but the raw reference exists now (remove the gap tag): {l.site}")
        for t in l.targets:
            if t.path not in facts.files:
                rep.problems.append(f"{l.site}: target file {t.path} does not exist")
            elif t.qualname is not None:
                lines = by_symbol.get((t.path, t.qualname))
                if not lines:
                    rep.problems.append(f"{l.site}: target symbol {t.path}::{t.qualname} does not exist")
                elif t.line is not None and t.line not in lines:
                    rep.problems.append(f"{l.site}: {t.path}::{t.qualname} starts at {lines}, not {t.line}")
    for s in facts.sites:
        if s.id not in label_ids:
            rep.problems.append(f"raw reference without a label: {s.id}")
    return rep
