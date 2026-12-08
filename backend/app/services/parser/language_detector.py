from __future__ import annotations

from pathlib import Path
from typing import Optional

# Single source of truth for extension -> language.
LANGUAGE_EXTENSIONS: dict[str, str] = {
    ".py": "python", ".pyi": "python",
    ".java": "java",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
    ".h": "cpp", ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp",  # .h: C++ until a C extractor exists
    ".html": "html", ".htm": "html", ".xhtml": "html",
    ".css": "css",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust",
    ".php": "php",
    ".rb": "ruby",
}


# Web assets: indexed as path-only rows (extractors/asset_extractor.py) so references to them can be checked.
from app.services.parser.extractors.asset_extractor import ASSET_EXTENSIONS as _ASSET_EXTENSIONS  # noqa: E402

LANGUAGE_EXTENSIONS.update({ext: "asset" for ext in _ASSET_EXTENSIONS})


def detect_language(file_path: str | Path) -> Optional[str]:
    return LANGUAGE_EXTENSIONS.get(Path(file_path).suffix.lower())

# Identifies the programming language from the extension.