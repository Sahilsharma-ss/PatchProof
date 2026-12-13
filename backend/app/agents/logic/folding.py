"""
Finding long runs of commented-out code (logic-v4, profiles.py: fold_comments), so a tool result can show one line naming the
range instead of the code nobody runs.

Conservative by design; when unsure, nothing is folded:
  * only languages whose comment syntax is known (C-style `//` and `/* */`; `#` for Python, Ruby and shell);
  * only comment-only lines: a line with code before its comment is never part of a run;
  * documentation stays: `/** ... */` doc blocks are never folded, Python docstrings are strings (never comments);
  * a run is folded only when it is long (MIN_LINES) and reads as code: at least CODE_SHARE of its non-blank lines look like
    statements, declarations or calls once the comment marker is removed (prose comments do not);
  * blank lines inside a run belong to it, a run never starts or ends with one.
The caller decides where folding applies (only files the pull request does not change) and keeps line numbers: a folded range is
named by its first and last line, and requesting exactly that range shows it.
"""
from __future__ import annotations

import re
from typing import Optional

MIN_LINES = 10            # shorter commented-out snippets cost little and are often an explanation
CODE_SHARE = 0.6          # share of a run's non-blank lines that must look like code
MIN_CODE_LINES = 5

_C_STYLE = {"js", "jsx", "mjs", "cjs", "ts", "tsx", "java", "c", "h", "cc", "cpp", "hpp", "cs", "go", "kt", "kts", "swift",
            "rs", "scala", "php", "dart"}
_HASH = {"py", "rb", "sh", "bash", "zsh"}

_CODE_C = re.compile(
    r"""^(?:
        (?:const|let|var|function|return|if|else|for|while|switch|case|break|continue|import|export|class|new|await|async|
           try|catch|finally|throw|public|private|protected|static|def|fn|func|package|using|yield)\b
      | [}\])]
      | \w[\w.\[\]'"]*\s*(?:[+\-*/%]?=|\+\+|--)(?!=)
      | \w[\w.]*\s*\(.*\)\s*[;{]?\s*$
      | .*(?:;|\{|=>\s*\{?|\)\s*\{)\s*$
    )""", re.X)
_CODE_HASH = re.compile(
    r"""^(?:
        (?:def|class|return|import|from|if|elif|else|for|while|try|except|finally|with|raise|yield|print|assert|lambda|
           async|await|pass|break|continue|global|nonlocal|del)\b
      | [}\])]
      | \w[\w.\[\]'"]*\s*(?:[+\-*/%]?=)(?!=)
      | \w[\w.]*\s*\(.*\)\s*$
      | .*:\s*$
    )""", re.X)


def language_of(path: str) -> Optional[str]:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    return "c" if ext in _C_STYLE else "hash" if ext in _HASH else None


_EMPTY = "\x00"            # a comment-only line with no content (a lone "/*", "*/" or "//"): part of a run, not counted


def _classify(lines: list[str], lang: str) -> list[Optional[str]]:
    """Per line: the comment's content (marker removed) for a comment-only line (_EMPTY when it has none), "" for a blank
    line, None for code or documentation."""
    out: list[Optional[str]] = []
    in_block = in_doc = False
    for raw in lines:
        s = raw.strip()
        if not s:
            out.append("")
            continue
        content: Optional[str]
        if lang == "hash":
            content = s.lstrip("#").strip() if s.startswith("#") and not s.startswith("#!") else None
        elif in_block or in_doc:
            content = None if in_doc else (s[:-2] if s.endswith("*/") else s).lstrip("*").strip()
            if "*/" in s:
                in_block = in_doc = False
        elif s.startswith("//"):
            content = s.lstrip("/").strip()
        elif s.startswith("/**"):
            content = None                                   # documentation block: never folded
            in_doc = "*/" not in s[3:]
        elif s.startswith("/*"):
            closed = "*/" in s[2:]
            content = s[2:].split("*/")[0].strip()
            in_block = not closed
        else:
            content = None
        out.append(content if content is None or content else _EMPTY)
    return out


def commented_out_blocks(path: str, lines: list[str], first_line: int = 1) -> list[tuple[int, int]]:
    """[(first, last), ...] line numbers (counting `first_line` as the number of lines[0]) of runs to fold."""
    lang = language_of(path)
    if lang is None:
        return []
    kinds = _classify(lines, lang)
    rx = _CODE_C if lang == "c" else _CODE_HASH
    blocks: list[tuple[int, int]] = []
    i, n = 0, len(lines)
    while i < n:
        if not kinds[i]:                                     # code, doc or blank: not a run start
            i += 1
            continue
        j, last = i, i
        while j < n and kinds[j] is not None:                # comment-only or blank lines
            if kinds[j]:
                last = j
            j += 1
        run = [k for k in kinds[i:last + 1] if k and k != _EMPTY]
        code = sum(1 for k in run if rx.match(k))
        if last - i + 1 >= MIN_LINES and code >= MIN_CODE_LINES and code >= CODE_SHARE * len(run):
            blocks.append((first_line + i, first_line + last))
        i = j
    return blocks
