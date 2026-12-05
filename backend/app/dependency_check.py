"""
Startup dependency validation (regression 2026-12-05, docs/26).

The server ran in a virtualenv that lacked sqlglot / tree-sitter-html / tree-sitter-css, so extractors silently failed to load.
This compares the running interpreter with `requirements.lock.txt` and with the extractor registry.

  * a pinned package that is NOT installed                       -> error
  * a parser-defining package (tree-sitter*, sqlglot) whose version differs from the pin -> error: a grammar change changes
    the extracted facts (docs/19), so the index would no longer match what the tests verified
  * any other version difference                                  -> warning
  * a registered extractor that cannot be loaded                  -> error

DEPENDENCY_CHECK=strict (default) refuses to start on errors; `warn` logs them; `off` skips the check.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

logger = logging.getLogger("patchproof.dependencies")
BACKEND_ROOT = Path(__file__).resolve().parent.parent
LOCK_FILE = BACKEND_ROOT / "requirements.lock.txt"
PARSER_DEFINING = re.compile(r"^(tree-sitter(-.*)?|sqlglot)$")
_PIN = re.compile(r"^([A-Za-z0-9_.\-]+)==([^\s;#]+)")


class DependencyError(RuntimeError):
    pass


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    interpreter: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_pins(lock_file: Path = LOCK_FILE) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in lock_file.read_text().splitlines():
        m = _PIN.match(line.strip())
        if m:
            pins[_norm(m.group(1))] = m.group(2)
    return pins


def installed_versions() -> dict[str, str]:
    return {_norm(d.metadata["Name"]): d.version for d in metadata.distributions() if d.metadata["Name"]}


def check(lock_file: Path = LOCK_FILE, *, installed: dict[str, str] | None = None, extractors: bool = True) -> Report:
    import sys
    report = Report(interpreter=sys.executable)
    try:
        pins = read_pins(lock_file)
    except OSError as exc:
        report.warnings.append(f"cannot read {lock_file.name}: {exc}")
        pins = {}
    have = installed_versions() if installed is None else installed
    for name, want in sorted(pins.items()):
        got = have.get(name)
        if got is None:
            report.errors.append(f"{name}=={want} is not installed")
        elif got != want:
            msg = f"{name} is {got}, pinned {want}"
            (report.errors if PARSER_DEFINING.match(name) else report.warnings).append(msg)
    if extractors:
        from app.services.parser.parser_manager import ParserManager
        manager = ParserManager()
        import importlib.util
        package = "app.services.parser"
        for language in sorted(manager.extractor_specs):
            module = manager.extractor_specs[language].split(":")[0]
            if importlib.util.find_spec(module, package=package) is None:
                continue                                    # registered but not implemented in this codebase (cpp, go, rust)
            if manager.get_extractor(language) is None:
                report.errors.append(f"extractor '{language}' cannot be loaded: {manager.unavailable_reason(language)}")
    return report


def enforce(mode: str | None = None) -> Report:
    mode = (mode or os.getenv("DEPENDENCY_CHECK", "strict")).strip().lower()
    if mode not in ("strict", "warn", "off"):
        raise DependencyError(f"DEPENDENCY_CHECK must be strict, warn or off, not {mode!r}")
    if mode == "off":
        return Report()
    report = check()
    for w in report.warnings:
        logger.warning("dependency: %s", w)
    if report.errors:
        text = ("dependency check failed for " + report.interpreter + ":\n  - " + "\n  - ".join(report.errors)
                + "\nFix: pip install -r requirements.txt -c requirements.lock.txt   (inside the environment that runs the backend)")
        if mode == "strict":
            raise DependencyError(text)
        logger.error(text)
    return report
