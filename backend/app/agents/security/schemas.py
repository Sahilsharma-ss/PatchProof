"""
The Security Agent's output: its `submit_review` schema and the checks of a submitted finding.

A security finding is a Logic Agent finding (same fields, same evidence rules, same SUSPECTED status) with security categories
and one more required field, the attack path: `source` (where attacker-controlled data or an attacker's request enters; for an
exposed secret, the line holding it) and `sink` (where it does harm). Both are quoted items checked exactly like evidence, and
on acceptance both are added to the finding's evidence, so the findings stage (L3) re-checks them at the pins and stores them
with no schema change. The path is also summarised at the start of `trigger`.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass
from typing import Optional

from app.agents.llm.base import ToolSpec
from app.agents.logic.evidence import check_evidence_item, check_finding
from app.agents.logic.schemas import _EVIDENCE, SUBMIT_SCHEMA as LOGIC_SUBMIT_SCHEMA, TEXT_LIMITS, Evidence, Finding

CATEGORIES = ("injection", "xss", "path_traversal", "broken_access_control", "secret_exposure", "insecure_deserialization",
              "crypto_misuse", "ssrf", "unsafe_configuration", "other_security")


def _schema() -> dict:
    s = copy.deepcopy(LOGIC_SUBMIT_SCHEMA)
    item = s["properties"]["findings"]["items"]
    item["properties"]["category"]["enum"] = list(CATEGORIES)
    item["properties"]["symbol"]["description"] = "Qualified name of the symbol with the vulnerability."
    item["properties"]["trigger"]["description"] = "How an attacker exploits it: a concrete request or input."
    item["properties"]["attack_path"] = {
        "type": "object",
        "description": "source: where attacker-controlled data or an attacker's request enters (for a secret: the line holding "
                       "it); sink: where it does harm. Both quoted verbatim from source you were shown.",
        "properties": {"source": _EVIDENCE, "sink": _EVIDENCE},
        "required": ["source", "sink"],
        "additionalProperties": False,
    }
    item["required"] = item["required"] + ["attack_path"]
    s["properties"]["summary"]["description"] = "What you examined (data flows, access checks) and concluded; material gaps."
    return s


SUBMIT_SCHEMA = _schema()
SUBMIT_SPEC = ToolSpec("submit_review", "Record your security review, once, at the end. findings may be empty.", SUBMIT_SCHEMA)


@dataclass
class SecurityFinding(Finding):
    attack_path: Optional[dict] = None

    def to_dict(self) -> dict:
        d = super().to_dict()
        if self.attack_path:
            d["attack_path"] = {k: {**v, "verified_lines": list(v["verified_lines"]) if v.get("verified_lines") else None}
                                for k, v in self.attack_path.items()}
        return d


def _same(a: Evidence, b: Evidence) -> bool:
    return (a.version, a.path, a.start_line, a.end_line) == (b.version, b.path, b.start_line, b.end_line)


def check_security_finding(raw, seen) -> tuple[Optional[dict], list[str]]:
    """The Logic Agent's checks with security categories, plus a valid attack path whose sink is in the pull request."""
    f, problems = check_finding(raw, seen, categories=CATEGORIES)
    if f is None:
        return f, problems
    ap = raw.get("attack_path")
    if not isinstance(ap, dict):
        problems.append("attack_path is missing (source and sink, each quoted from source you were shown)")
        return f, problems
    source, ps = check_evidence_item(ap.get("source"), seen, "attack_path.source")
    sink, pk = check_evidence_item(ap.get("sink"), seen, "attack_path.sink")
    problems.extend(ps + pk)
    if sink is not None and not pk and sink.version != "pr":
        problems.append("attack_path.sink must be in the pull request version (version 'pr')")
    if problems:
        return f, problems
    for item in (source, sink):                    # both ends become evidence: L3 re-checks them at the pins
        if not any(_same(item, e) for e in f["evidence"]):
            f["evidence"].append(item)
    f["attack_path"] = {"source": asdict(source), "sink": asdict(sink)}
    path = f"Attack path: {source.path}:{source.start_line} -> {sink.path}:{sink.start_line}. "
    f["trigger"] = (path + f["trigger"])[:TEXT_LIMITS["trigger"] + len(path)]
    return f, problems


def build_security_finding(f: dict, n: int) -> SecurityFinding:
    return SecurityFinding(id=f"S{n}", **f)
