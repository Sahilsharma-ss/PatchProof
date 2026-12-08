"""
Common contract for every language extractor.

An extractor reports what a file DECLARES and REFERENCES, as FileInfo /
SymbolInfo. It never resolves references across files; that is the job of
dependency_resolver.py.

To add a language:
    1. Subclass BaseExtractor, set `language` and `extensions`.
    2. Implement `extract_source` and return a FileInfo.
    3. Add one line to EXTRACTOR_CLASSES in parser_manager.py.
"""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import ClassVar, Optional

from app.services.parser.models.parser_models import FileInfo

_LINE_SPLIT = re.compile(r"\r\n|\r|\n")


class BaseExtractor(ABC):
    # Canonical language id used as the key in the ParserManager registry.
    language: ClassVar[str] = ""
    # Lower-case file extensions this extractor handles, e.g. (".java",).
    extensions: ClassVar[tuple[str, ...]] = ()

    def __init__(
        self,
        repo_root: str | Path | None = None,
        max_file_bytes: int = 5_000_000,
        raise_on_error: bool = False,
    ) -> None:
        self.repo_root = Path(repo_root).resolve() if repo_root else None
        self.max_file_bytes = max_file_bytes
        self.raise_on_error = raise_on_error

    # ------------------------------------------------------------------
    # Contract
    # ------------------------------------------------------------------

    @abstractmethod
    def extract_source(
        self,
        source: str,
        file_path: str | Path = "<string>",
        encoding: str = "utf-8",
    ) -> FileInfo:
        """Parse already-decoded source text. Must not raise on bad input:
        return FileInfo(parse_error=...) instead (unless raise_on_error)."""

    # ------------------------------------------------------------------
    # Shared behaviour (override only if the language needs it)
    # ------------------------------------------------------------------

    def extract(self, file_path: str | Path) -> FileInfo:
        path = Path(file_path)
        try:
            if path.stat().st_size > self.max_file_bytes:
                return self._failure(
                    path, f"file larger than {self.max_file_bytes} bytes"
                )
            data = path.read_bytes()
        except OSError as exc:
            if self.raise_on_error:
                raise
            return self._failure(path, f"{type(exc).__name__}: {exc}")

        source, encoding = self._decode(data)
        return self.extract_source(source, file_path=path, encoding=encoding)

    def supports(self, file_path: str | Path) -> bool:
        return Path(file_path).suffix.lower() in self.extensions

    # ------------------------------------------------------------------
    # Helpers for subclasses
    # ------------------------------------------------------------------

    @staticmethod
    def _decode(data: bytes) -> tuple[str, str]:
        try:
            return data.decode("utf-8-sig"), "utf-8"
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace"), "utf-8 (lossy)"

    def _relative_path(self, path: Path) -> str:
        if self.repo_root is not None:
            try:
                return path.resolve().relative_to(self.repo_root).as_posix()
            except (ValueError, OSError):
                pass
        return path.as_posix()

    def _new_file_info(
        self, path: Path, source: str, encoding: str = "utf-8"
    ) -> FileInfo:
        """FileInfo with all language-independent fields filled in."""
        lines = _LINE_SPLIT.split(source)
        if lines and lines[-1] == "":
            lines.pop()
        return FileInfo(
            file_path=str(path),
            language=self.language,
            start_line=1,
            end_line=max(1, len(lines)),
            relative_path=self._relative_path(path),
            encoding=encoding,
            content_hash=hashlib.sha256(
                source.encode("utf-8", errors="replace")
            ).hexdigest(),
        )

    def _failure(self, path: Path, message: str) -> FileInfo:
        return FileInfo(
            file_path=str(path),
            language=self.language,
            relative_path=self._relative_path(path),
            parse_error=message,
        )