"""
Error text that is safe to store on a scan and show in the UI.

A database error's string carries the full SQL statement and its bound parameters (repository and row ids, paths,
evidence). That belongs in the backend log, not in `scans.error_message`, which the API returns to every user who can
read the repository. `public_error` keeps the class and the first line of the database's own message, plus a short
reference that is also written to the log next to the full traceback; `scrub` removes SQL and parameters from text
that was stored before this existed.
"""
from __future__ import annotations

import re
import uuid

PUBLIC_MAX = 300

_SQL_TAIL = re.compile(r"\s*\[SQL:.*?(?=\s\|\s|$)", re.S)          # "[SQL: ...] [parameters: ...]" up to the next " | "
_BACKGROUND = re.compile(r"\s*\(Background on this error at: [^)]*\)")


def new_ref() -> str:
    return uuid.uuid4().hex[:8]


def public_error(exc: BaseException, ref: str | None = None) -> str:
    """'<Class>: <first line of the message>' without SQL or parameters, plus '(log ref <ref>)'."""
    orig = getattr(exc, "orig", None)                  # SQLAlchemy DBAPIError wraps the driver's exception
    src = orig if isinstance(orig, BaseException) else exc
    first = scrub(str(src)).strip().splitlines()[0] if str(src).strip() else ""
    text = f"{type(src).__name__}: {first}" if first else type(src).__name__
    text = text[:PUBLIC_MAX]
    return f"{text} (log ref {ref})" if ref else text


def scrub(text: str | None) -> str | None:
    """Remove SQL statements, bound parameters and SQLAlchemy help links from stored error text."""
    if not text:
        return text
    out = _BACKGROUND.sub("", _SQL_TAIL.sub(" [SQL details omitted]", text))
    return out
