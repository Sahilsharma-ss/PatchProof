"""
"Security focus": where in the changed code a security reviewer should look first. Pattern hits, never findings.

    hints = find_hints(initial_context)          # FocusHints: changed lines that match a risky pattern, sensitive files
    text = render_focus(hints)                   # a short section for the first message

Only lines this pull request changed are scanned: lines added in the pull request version and lines removed from the base
version of every changed symbol whose source is in the initial context (so a hint never points at code the model was not
shown, and quoting it is valid evidence). A removed line is scanned only for protections (an access check, validation,
escaping) because removing those is the risk. The patterns are deliberately broad: a hint costs one line of prompt, a missed
lead costs a vulnerability; the model decides. File paths that suggest authentication, access control, routing or
configuration are listed as sensitive.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

MAX_HINTS = 25
MAX_SNIPPET = 160

# (label, pattern) for ADDED lines. Case-insensitive unless noted in the pattern.
ADDED_PATTERNS: list[tuple[str, re.Pattern]] = [(label, re.compile(rx, re.I)) for label, rx in (
    ("user input", r"\brequest\.(args|form|values|json|data|files|cookies|headers|get_json|query_params|GET|POST|body)\b"
                   r"|\breq\.(body|query|params|cookies|headers|files)\b|\binput\s*\(|\bsys\.argv\b|\bprocess\.argv\b"
                   r"|getParameter\s*\(|@RequestParam|@PathVariable|@RequestBody|location\.(search|hash)|URLSearchParams"),
    ("query built from text", r"\b(execute|executemany|executescript|raw|query|exec)\s*\(\s*(f[\"']|[\"'][^\"']*[\"']\s*(%|\+|\.format)|`[^`]*\$\{)"
                              r"|\b(select|insert|update|delete)\b[^;\n]*[\"'`]\s*(\+|%)\s*\w"),
    ("shell command", r"\bos\.(system|popen)\s*\(|subprocess\.\w+\([^)]*shell\s*=\s*True|\bchild_process\b|\bexecSync\s*\("
                      r"|\bexec\s*\(\s*[`\"'][^`\"']*(\$\{|\"\s*\+)|Runtime\.getRuntime\(\)\.exec"),
    ("dynamic code", r"(?<![\w.])eval\s*\(|(?<![\w.])exec\s*\(|new\s+Function\s*\(|setTimeout\s*\(\s*[\"'`]"),
    ("HTML output", r"\.innerHTML\b|\.outerHTML\b|dangerouslySetInnerHTML|document\.write\s*\(|\|\s*safe\b|mark_safe\s*\("
                    r"|Markup\s*\(|v-html|insertAdjacentHTML"),
    ("file path", r"\bopen\s*\(|send_file\s*\(|send_from_directory\s*\(|\bsendFile\s*\(|readFile(Sync)?\s*\(|createReadStream\s*\("
                  r"|new\s+File\s*\(|Paths\.get\s*\("),
    ("deserialization", r"\bpickle\.loads?\s*\(|\bmarshal\.loads\s*\(|yaml\.load\s*\((?![^)]*SafeLoader)|ObjectInputStream"
                        r"|\bunserialize\s*\(|jsonpickle\.decode"),
    ("weak crypto or TLS", r"\b(md5|sha1)\b|\bDES\b|\bECB\b|verify\s*=\s*False|_create_unverified_context|rejectUnauthorized\s*:\s*false"
                           r"|\brandom\.(random|randint|choice)\s*\(.*(token|secret|password|key)|Math\.random\(\).*(token|secret|key)"),
    ("outbound request", r"\brequests\.(get|post|put|delete|request)\s*\(|\burlopen\s*\(|\bhttpx\.\w+\s*\(|\bfetch\s*\(|axios\.\w+\s*\("),
    ("possible secret", r"(password|passwd|secret|api[_-]?key|access[_-]?key|private[_-]?key|token)\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']"
                        r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk_(live|test)_[0-9A-Za-z]{10,}"),
    ("security setting", r"Access-Control-Allow-Origin[\"']?\s*[:,]\s*[\"']\*|origins?\s*=\s*[\"']\*|\bDEBUG\s*=\s*True\b"
                         r"|(secure|httponly)\s*=\s*False|csrf_exempt|@csrf_exempt|cors\(\s*\)"),
)]

# Protections whose REMOVAL is a lead (scanned on removed base lines only).
REMOVED_PATTERNS: list[tuple[str, re.Pattern]] = [(label, re.compile(rx, re.I)) for label, rx in (
    ("removed protection", r"login_required|permission|authori[sz]|authenticat|is_admin|is_staff|has_perm|requires_auth|@secured"
                           r"|PreAuthorize|csrf|sanitiz|escape|validate|allowlist|whitelist|basename|realpath|normpath"),
)]

SENSITIVE_PATH = re.compile(r"(^|/)(auth|login|logout|session|sessions|permission|permissions|acl|security|middleware|routes?"
                            r"|api|views?|controllers?|handlers?|settings|config|admin|users?|accounts?)(/|\.|_|$)", re.I)


@dataclass
class Hint:
    label: str
    path: str
    line: int
    version: str                                   # "pr" (an added line) or "base" (a removed line)
    text: str


@dataclass
class FocusHints:
    hints: list[Hint] = field(default_factory=list)
    sensitive_files: list[str] = field(default_factory=list)
    scanned_symbols: int = 0
    more: int = 0                                  # hints beyond MAX_HINTS

    def stats(self) -> dict:
        return {"hints": len(self.hints), "hints_beyond_limit": self.more, "sensitive_files": len(self.sensitive_files),
                "scanned_symbols": self.scanned_symbols, "labels": sorted({h.label for h in self.hints})}


def _changed_lines(s) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """(added lines in the PR version, removed lines from the base version) of one changed symbol, with file line numbers."""
    after = s.source.splitlines() if s.source is not None else []
    before = s.base_source.splitlines() if s.base_source is not None else []
    a0, b0 = s.source_start_line or 1, s.base_source_start_line or 1
    added, removed = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed.extend((b0 + i, before[i]) for i in range(i1, i2))
        if tag in ("replace", "insert"):
            added.extend((a0 + j, after[j]) for j in range(j1, j2))
    return added, removed


def find_hints(context) -> FocusHints:
    b = context.bundle
    shown = getattr(context, "source_shown", None)
    out = FocusHints(sensitive_files=sorted({f.path for f in b.changed_files if SENSITIVE_PATH.search(f.path)}))
    seen: set[tuple] = set()
    found: list[Hint] = []
    for i, s in enumerate(b.symbols):
        if shown is not None and i not in shown:
            continue                               # its source is not in the text: a hint would point at unseen code
        if s.source is None and s.base_source is None:
            continue
        out.scanned_symbols += 1
        added, removed = _changed_lines(s)
        for version, lines, patterns in (("pr", added, ADDED_PATTERNS), ("base", removed, REMOVED_PATTERNS)):
            for n, text in lines:
                for label, rx in patterns:
                    if rx.search(text) and (s.path, n, version, label) not in seen:
                        seen.add((s.path, n, version, label))
                        found.append(Hint(label, s.path, n, version, text.strip()[:MAX_SNIPPET]))
    out.hints, out.more = found[:MAX_HINTS], max(0, len(found) - MAX_HINTS)
    return out


def render_focus(h: FocusHints) -> str:
    lines = ["## Security focus (pattern hits in the changed lines: leads to check, not findings)"]
    if h.sensitive_files:
        lines.append("Sensitive files changed (auth, access control, routing or configuration by name): " + ", ".join(h.sensitive_files))
    if h.hints:
        for x in h.hints:
            where = "removed from base" if x.version == "base" else "pr"
            lines.append(f"- [{x.label}] {x.path}:{x.line} ({where}): {x.text}")
        if h.more:
            lines.append(f"- ... {h.more} more hit(s) not listed")
    else:
        lines.append("No risky pattern matched in the changed lines shown. Patterns cannot see a missing access check or an "
                     "unsafe data flow: check those anyway.")
    return "\n".join(lines)


def render_prior(prior: dict) -> str:
    """Findings of agents that ran earlier in this review (validated ones when available), so they are not reported twice."""
    rows = []
    for agent, outcome in (prior or {}).items():
        result = getattr(outcome, "result", None) or {}
        findings = result.get("validated_findings")
        findings = [f for f in findings if f.get("status") == "SUSPECTED"] if findings is not None else result.get("findings") or []
        for f in findings[:20]:
            rows.append(f"- {agent}: {f.get('title', '?')} at {f.get('path', '?')}:{f.get('start_line', '?')}-{f.get('end_line', '?')}"
                        f" ({f.get('category', '?')})")
    if not rows:
        return ""
    return "## Findings already reported by earlier agents in this review (do not report them again)\n" + "\n".join(rows)
