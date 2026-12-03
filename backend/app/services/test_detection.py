"""
Deterministic "is this a test file?" rules (no AI involved).

Conventions covered:
  Python      test_*.py, *_test.py, conftest.py, anything under tests/ or test/
  JS / TS     *.test.* and *.spec.*, anything under __tests__/, tests/ or test/
  Java        *Test.java, *Tests.java, *IT.java, anything under src/test/

This is a heuristic on naming and layout. A repository with unusual conventions
can be mis-classified; the flag is stored per file so it can be corrected later
(e.g. from per-repository configuration).
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

_TEST_DIRS = {"test", "tests", "__tests__", "__test__", "spec", "specs"}

_PY_NAME = re.compile(r"^(test_.*|.*_test|conftest)\.py$")
_JS_NAME = re.compile(r"^.*\.(test|spec)\.(js|jsx|mjs|cjs|ts|tsx)$")
_JAVA_NAME = re.compile(r"^.*(Test|Tests|IT|TestCase)\.java$")


def is_test_file(relative_path: str, language: str | None = None) -> bool:
    path = PurePosixPath(relative_path.replace("\\", "/"))
    name = path.name
    parts = [p.lower() for p in path.parts[:-1]]

    if _PY_NAME.match(name) or _JS_NAME.match(name) or _JAVA_NAME.match(name):
        return True

    if any(p in _TEST_DIRS for p in parts):
        return True

    # Maven / Gradle layout: src/test/java/...
    for i in range(len(parts) - 1):
        if parts[i] == "src" and parts[i + 1] == "test":
            return True

    return False
