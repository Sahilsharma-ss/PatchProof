"""
The Security Agent's gate: decide, without a model, whether a pull request can change security at all.

    decision = decide(initial_context, pinned)       # GateDecision: skip (and why), with a verdict for every changed file

Which files changed comes from git, not from the knowledge base: the index only holds files it can parse, so a changed
requirements.txt, package.json, Dockerfile, .env or CI workflow is not in it, and deciding from the index alone would skip a
pull request that changes a dependency plus a comment. `git diff --name-status <base> <head>` in the repository's clone
(the pinned base commit against the pinned head, tree against tree, as the pull request layer itself compares) lists every
file, dotfiles and unindexed types included; the two versions of a code file are read from the same commits.

A pull request is skipped ONLY when every changed file is provably inert for security:
  * documentation (.md, .rst, .adoc, README/LICENSE/CHANGELOG..., .txt by such a name or under docs/), styling (.css, .scss,
    .sass, .less) or raster images (.png, .jpg, .gif, .ico, .webp, .bmp), added, modified or deleted;
  * or a modified Python / JavaScript / TypeScript / Java file whose two versions are equal apart from comments, whitespace
    and formatting (the impact analysis's semantic hash, app/impact/semantic.py), for Python also apart from docstrings, and
    for JavaScript / TypeScript also apart from optional semicolons (the statement structure is still compared).
Everything else runs the agent: any real code change, HTML/templates and SVG (they can carry script), configuration,
dependency manifests, SQL, migrations, added / deleted code files, unknown file types. Anything that cannot be decided (no
clone, a commit missing from it, git failing or timing out, a file too large or not text, a syntax error) also runs the
agent: the gate only ever skips on proof, never on the absence of a keyword.
"""
from __future__ import annotations

import ast
import hashlib
import logging
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Optional

logger = logging.getLogger(__name__)

DOC_EXT = frozenset({".md", ".markdown", ".rst", ".adoc"})
# .txt is documentation only by name or under docs/: requirements.txt, constraints.txt, robots.txt ... are not.
DOC_NAMES = frozenset({"license", "licence", "changelog", "changes", "authors", "contributors", "notice", "copying", "readme"})
STYLE_EXT = frozenset({".css", ".scss", ".sass", ".less"})
IMAGE_EXT = frozenset({".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".bmp"})     # not .svg: it can carry script
CODE_LANG = {".py": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
             ".ts": "typescript", ".tsx": "typescript", ".java": "java"}

MAX_FILES = 1000                  # a larger change is reviewed without classifying it
MAX_FILE_BYTES = 1_000_000        # a larger version is not compared (reviewed)
GIT_TIMEOUT_SECONDS = 20
_SHA = re.compile(r"^[0-9a-f]{40}$")

INERT, RUN = "INERT", "RUN"


@dataclass
class FileVerdict:
    path: str
    verdict: str                                   # INERT | RUN
    why: str


@dataclass
class GateDecision:
    skip: bool
    reason: str
    files: list[FileVerdict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"skip": self.skip, "reason": self.reason, "files": [asdict(f) for f in self.files]}


# ------------------------------------------------------------------------------------------------ git, read-only

class GitView:
    """The two git questions the gate asks, on a local clone. Any failure is None (the gate then reviews)."""

    def __init__(self, clone: Path, timeout: int = GIT_TIMEOUT_SECONDS):
        self.clone, self.timeout = Path(clone), timeout

    def _git(self, *args: str) -> Optional[bytes]:
        if not (self.clone / ".git").exists() and not (self.clone / "HEAD").exists():
            return None
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_PAGER": "cat", "LC_ALL": "C"}
        try:
            r = subprocess.run(["git", "-C", str(self.clone), *args], capture_output=True, timeout=self.timeout, check=False,
                               env=env)
        except (subprocess.TimeoutExpired, OSError):
            return None
        return r.stdout if r.returncode == 0 else None

    def changed(self, base: str, head: str) -> Optional[list[tuple[str, str]]]:
        """[(status letter, path)] of every file that differs between the two commits (renames as delete + add)."""
        out = self._git("diff", "--name-status", "-z", "--no-renames", "--no-ext-diff", base, head, "--")
        if out is None:
            return None
        parts = out.decode("utf-8", "replace").split("\0")
        pairs = [(parts[i][:1], parts[i + 1]) for i in range(0, len(parts) - 1, 2) if parts[i]]
        return pairs

    def show(self, sha: str, path: str) -> Optional[str]:
        out = self._git("cat-file", "blob", f"{sha}:{path}")
        if out is None or len(out) > MAX_FILE_BYTES:
            return None
        try:
            return out.decode("utf-8")
        except UnicodeDecodeError:
            return None


def default_git(pinned) -> GitView:
    from app.services import git_workspace
    return GitView(git_workspace.repo_path(pinned.access.full_name))


# ------------------------------------------------------------------------------------------------ classification

def _kind(path: str) -> Optional[str]:
    p = PurePosixPath(path)
    ext = p.suffix.lower()
    named_doc = p.stem.lower() in DOC_NAMES
    if ext in DOC_EXT or (not ext and p.name.lower() in DOC_NAMES) or (ext == ".txt" and (named_doc or "docs" in p.parts[:-1])):
        return "documentation"
    if ext in STYLE_EXT:
        return "styling"
    if ext in IMAGE_EXT:
        return "image"
    return None


def _py_without_docs(text: str) -> str:
    """ast.dump without positions, comments (gone already) and docstrings: equal for docstring/comment/formatting-only edits."""
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(tree)


def code_equivalent(path: str, language: str, before: str, after: str) -> Optional[str]:
    """Why two versions of a code file are equivalent for security ("comments and formatting only", ...), or None."""
    if language == "python":
        try:
            if ast.dump(ast.parse(before)) == ast.dump(ast.parse(after)):
                return "comments and formatting only"
            if _py_without_docs(before) == _py_without_docs(after):
                return "docstrings, comments and formatting only"
        except (SyntaxError, ValueError):
            return None
        return None
    from app.impact.semantic import semantic_hash
    a, b = semantic_hash(path, language, before.encode("utf-8")), semantic_hash(path, language, after.encode("utf-8"))
    if a is not None and a == b:
        return "comments and formatting only"
    if language in ("javascript", "typescript"):
        a, b = _js_hash_no_semicolons(path, language, before), _js_hash_no_semicolons(path, language, after)
        if a is not None and a == b:
            return "comments, optional semicolons and formatting only"
    return None


def _js_hash_no_semicolons(path: str, language: str, text: str) -> Optional[str]:
    """
    The impact analysis's JavaScript/TypeScript hash (node types, leaf text, comments dropped) without the text of `;` leaves.
    Formatters add or drop optional semicolons (`return lo` -> `return lo;`); the node structure is still hashed, so a line
    break that changes how statements are split (automatic semicolon insertion: `return` / `value` on two lines) still
    differs. Used only to decide the security gate: the impact analysis keeps its stricter hash.
    """
    from app.impact.semantic import _COMMENTS, _ts_parser
    try:
        tree = _ts_parser("tsx" if path.endswith(".tsx") else language).parse(text.encode("utf-8"))
    except Exception:                                # noqa: BLE001 - cannot establish equivalence
        return None
    if tree.root_node.has_error:
        return None
    h, stack = hashlib.sha256(), [(tree.root_node, False)]
    while stack:
        node, leaving = stack.pop()
        if leaving:
            h.update(b")")
            continue
        if node.type in _COMMENTS or (node.child_count == 0 and node.type == ";"):
            continue
        if node.type == "ERROR" or node.is_missing:
            return None
        h.update(b"(" + node.type.encode())
        if node.child_count == 0:
            h.update(b":" + (node.text or b""))
        stack.append((node, True))
        stack.extend((c, False) for c in reversed(node.children))
    return h.hexdigest()


def _verdict(status: str, path: str, git: GitView, base: str, head: str) -> FileVerdict:
    kind = _kind(path)
    if kind and status in ("A", "M", "D"):
        return FileVerdict(path, INERT, kind)
    language = CODE_LANG.get(PurePosixPath(path).suffix.lower())
    if language is None:
        return FileVerdict(path, RUN, "not documentation, styling, an image or comparable code")
    if status != "M":
        return FileVerdict(path, RUN, {"A": "code file added", "D": "code file deleted"}.get(status, f"code file changed ({status})"))
    before, after = git.show(base, path), git.show(head, path)
    if before is None or after is None:
        return FileVerdict(path, RUN, "a version could not be read")
    why = code_equivalent(path, language, before, after)
    return FileVerdict(path, INERT, why) if why else FileVerdict(path, RUN, "code changed")


def decide(context, pinned, *, git: Optional[GitView] = None) -> GateDecision:
    """See the module docstring. Never raises: anything unexpected is a reason to run the agent."""
    try:
        pins = pinned.pins
        base, head = (pins.base_commit_sha or "").lower(), (pins.head_sha or "").lower()
        if not (_SHA.match(base) and _SHA.match(head)):
            return GateDecision(False, "the pinned commits are unknown; the change cannot be classified")
        git = git or default_git(pinned)
        changed = git.changed(base, head)
        if changed is None:
            return GateDecision(False, "git could not list the changed files (clone or commits missing)")
        if not changed:
            return GateDecision(False, "git lists no changed file; the change cannot be classified")
        if len(changed) > MAX_FILES:
            return GateDecision(False, f"more than {MAX_FILES} changed files; not classified")
        files = [_verdict(status, path, git, base, head) for status, path in changed]
    except Exception as e:                       # noqa: BLE001 - when in doubt, review
        logger.warning("security gate could not decide (%s): reviewing", type(e).__name__)
        return GateDecision(False, f"the change could not be classified ({type(e).__name__})")
    running = [f for f in files if f.verdict == RUN]
    if running:
        return GateDecision(False, f"{len(running)} of {len(files)} changed file(s) can affect security", files)
    kinds = sorted({f.why for f in files})
    return GateDecision(True, "no security-relevant change (" + "; ".join(kinds) + ")", files)
