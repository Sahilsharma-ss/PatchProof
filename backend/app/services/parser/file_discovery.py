from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Iterable, Optional

from app.services.parser.language_detector import detect_language

# Dot-directories (.git, .venv, .idea, ...) and dotfiles (.env, ...) are always skipped.
IGNORED_DIRECTORIES = frozenset({
    "__pycache__", "node_modules", "venv", "env", "site-packages",
    "build", "dist", "target", "vendor", "coverage",
})
IGNORED_SUFFIXES = (".min.js", ".min.mjs", ".bundle.js")


def discover_files(
    repository_path: str | Path,
    ignore_dirs: Iterable[str] = IGNORED_DIRECTORIES,
    is_candidate: Callable[[Path], Optional[str]] = detect_language,
) -> list[Path]:
    """Absolute, sorted paths of files that `is_candidate` accepts.
    Never follows symlinks."""
    root = Path(repository_path).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Repository path does not exist: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Repository path is not a directory: {root}")

    ignored = set(ignore_dirs)
    found: list[Path] = []

    for current, dirs, names in os.walk(root, followlinks=False):
        base = Path(current)
        dirs[:] = sorted(
            d for d in dirs
            if d not in ignored and not d.startswith(".") and not (base / d).is_symlink()
        )
        for name in names:
            if name.startswith(".") or name.endswith(IGNORED_SUFFIXES):
                continue
            path = base / name
            if path.is_symlink() or not is_candidate(path):
                continue
            found.append(path)

    return sorted(found)


# Finds source files inside a repository.