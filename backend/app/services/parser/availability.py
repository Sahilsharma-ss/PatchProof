"""
Extractor availability guard.

A file whose language is known but whose extractor cannot be loaded (a missing or mismatched dependency in the process that
runs the scan) is neither parsed nor "deleted from the repository". Treating it as absent erased 33 of CityMatch's 42 indexed
files and published the result as COMPLETED (regression of 2026-12-05). The rule, enforced by every indexing path:

  * an extractor that FAILED TO LOAD (reason other than "no extractor registered") for any language present in the tree
    stops the run before anything is written: an environment fault must not yield a partial index;
  * a file that is stored and is now "unsupported" is never deleted for that reason, and also stops the run.

Only a language that was never registered (no extractor exists at all) and has no stored files is skipped silently.
"""
from __future__ import annotations

from typing import Iterable, Mapping

NOT_REGISTERED = "no extractor registered"


class ExtractorUnavailable(RuntimeError):
    """The scan cannot be trusted to see the whole repository; nothing was written."""


def guard_extractors(unavailable: Mapping[str, str], unsupported: Iterable[str], stored_paths: Iterable[str]) -> None:
    broken = {lang: why for lang, why in unavailable.items() if why != NOT_REGISTERED}
    stored = set(stored_paths)
    orphaned = sorted(p for p in unsupported if p in stored)
    if not broken and not orphaned:
        return
    parts = []
    if broken:
        parts.append("extractor(s) failed to load: " + "; ".join(f"{k} ({v})" for k, v in sorted(broken.items()))
                     + ". Install the dependencies of the interpreter that runs the backend "
                       "(pip install -r requirements.txt -c requirements.lock.txt) and rescan")
    if orphaned:
        parts.append(f"{len(orphaned)} indexed file(s) cannot be extracted now, e.g. " + ", ".join(orphaned[:5]))
    raise ExtractorUnavailable("scan refused, no data was changed: " + " | ".join(parts))
