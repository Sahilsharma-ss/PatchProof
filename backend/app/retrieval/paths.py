"""
Repository-relative path validation. A path is only ever used as a database lookup key against the
files indexed for a snapshot, but it is validated anyway so odd input is rejected early and never
reaches a Git argument.
"""
from __future__ import annotations

import re

from .errors import InvalidArgument
from .limits import MAX_PATH_BYTES

_DRIVE = re.compile(r"^[A-Za-z]:")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _check_text(raw, what: str) -> str:
    if not isinstance(raw, str):
        raise InvalidArgument(f"{what} must be a string.")
    if len(raw.encode("utf-8", "surrogatepass")) > MAX_PATH_BYTES:
        raise InvalidArgument(f"{what} is too long.")
    if _CONTROL.search(raw):
        raise InvalidArgument(f"{what} contains control characters.")
    if "\\" in raw:
        raise InvalidArgument(f"{what} must use '/' separators.")
    if raw.startswith("/") or _DRIVE.match(raw):
        raise InvalidArgument(f"{what} must be relative to the repository root.")
    return raw


def _check_segments(parts: list[str], what: str) -> None:
    for part in parts:
        if part in ("", ".", ".."):
            raise InvalidArgument(f"{what} must not contain empty, '.' or '..' segments.")


def normalize_file_path(raw) -> str:
    """A file path such as 'src/app/main.py'. No trailing slash, no traversal."""
    text = _check_text(raw, "path")
    if text == "":
        raise InvalidArgument("path is required.")
    _check_segments(text.split("/"), "path")
    return text


def normalize_dir_path(raw) -> str:
    """A directory path; '' (or None) is the repository root. One trailing slash is accepted."""
    if raw is None:
        return ""
    text = _check_text(raw, "path")
    if text.endswith("/"):
        text = text[:-1]
    if text == "":
        return ""
    _check_segments(text.split("/"), "path")
    return text
