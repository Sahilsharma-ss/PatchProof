"""
Line-granular slicing of source bytes, using the SAME line rule as the extractor that produced the line numbers.

  "universal" rule (Python): lines end at \r\n, \r or \n (the extractor splits on that, as the language does)
  default ("lf", tree-sitter languages): lines end at \n only (a \r before it stays part of the line)
The rule of each language is registered in app/services/parser/versions.py (LINE_RULES), not decided here.

Other Unicode separators (U+2028 and friends) never end a line. Slicing keeps the original terminators, so
the returned text is exactly the file's bytes for that range. A file that ends with a terminator has no
extra empty last line.
"""
from __future__ import annotations

import re
from typing import Optional

from app.services.parser.versions import line_rule

_UNIVERSAL_RULE = re.compile(rb"\r\n|\r|\n")
_LF_RULE = re.compile(rb"\n")
_WIDE = ("utf-16", "utf-32", "utf_16", "utf_32")


def uses_universal_newlines(language: Optional[str]) -> bool:
    return line_rule(language) == "universal"


uses_python_rule = uses_universal_newlines          # old name, kept for callers outside this package


def split_lines(data: bytes, language: Optional[str]) -> list[bytes]:
    """Lines with their terminators. b'a\\nb' -> [b'a\\n', b'b']; b'a\\n' -> [b'a\\n']; b'' -> []."""
    rule = _UNIVERSAL_RULE if uses_universal_newlines(language) else _LF_RULE
    out, start = [], 0
    for m in rule.finditer(data):
        out.append(data[start:m.end()])
        start = m.end()
    if start < len(data):
        out.append(data[start:])
    return out


def codec_for(label: Optional[str]) -> str:
    """The Python codec for the encoding label stored at scan time ('utf-8', 'utf-8 (lossy)', 'latin-1', ...)."""
    name = (label or "utf-8").split()[0].strip().lower() or "utf-8"
    try:
        __import__("codecs").lookup(name)
    except LookupError:
        return "utf-8"
    return name


def is_wide_encoding(codec: str) -> bool:
    """UTF-16/32 cannot be sliced at byte level on newline bytes."""
    return codec.replace("-", "_").startswith(_WIDE)


def decode(data: bytes, codec: str) -> str:
    return data.decode(codec, errors="replace")
