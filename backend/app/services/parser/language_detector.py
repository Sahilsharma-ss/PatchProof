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
    ".go": "go",
    ".rs": "rust",
    ".php": "php",
    ".rb": "ruby",
}


def detect_language(file_path: str | Path) -> Optional[str]:
    return LANGUAGE_EXTENSIONS.get(Path(file_path).suffix.lower())

# Identifies the programming language from the extension.