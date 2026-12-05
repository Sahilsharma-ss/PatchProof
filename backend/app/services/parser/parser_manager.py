"""
Language-independent parser manager.

discover_files -> detect language -> matching extractor -> FileInfo.
Extractors load lazily; a missing one only disables that language.
One broken file never stops a run: it becomes a FileInfo with parse_error.
"""
from __future__ import annotations

import importlib
import inspect
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

from app.services.parser.extractors.base_extractor import BaseExtractor
from app.services.parser.isolation import ExtractionBudget, IsolatedExtractor
from app.services.parser.file_discovery import IGNORED_DIRECTORIES, discover_files
from app.services.parser.language_detector import LANGUAGE_EXTENSIONS
from app.services.parser.models.parser_models import FileInfo

logger = logging.getLogger(__name__)

# language -> "<module relative to this package>:<ClassName>"
EXTRACTOR_CLASSES: dict[str, str] = {
    "python": ".extractors.python_extractor:PythonExtractor",
    "java": ".extractors.java_extractor:JavaExtractor",
    "cpp": ".extractors.cpp_extractor:CppExtractor",
    "javascript": ".extractors.javascript_extractor:JavaScriptExtractor",
    "typescript": ".extractors.typescript_extractor:TypeScriptExtractor",
    "asset": ".extractors.asset_extractor:AssetExtractor",
    "html": ".extractors.html_extractor:HtmlExtractor",
    "css": ".extractors.css_extractor:CssExtractor",
    "sql": ".extractors.sql.extractor:SqlExtractor",
    "go": ".extractors.go_extractor:GoExtractor",
    "rust": ".extractors.rust_extractor:RustExtractor",
}


@dataclass
class ParseResult:
    repository_path: str = ""
    files: list[FileInfo] = field(default_factory=list)
    # Known language but no usable extractor (relative paths).
    unsupported: list[str] = field(default_factory=list)
    # language -> why its extractor is unavailable.
    unavailable_languages: dict[str, str] = field(default_factory=dict)
    # Set when extraction ran in worker processes under a budget: files, timeouts, crashes, seconds, ...
    extraction: dict[str, Any] = field(default_factory=dict)

    @property
    def failed(self) -> list[FileInfo]:
        return [f for f in self.files if f.parse_error]

    @property
    def succeeded(self) -> list[FileInfo]:
        return [f for f in self.files if not f.parse_error]

    def count_by_language(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for info in self.files:
            counts[info.language] = counts.get(info.language, 0) + 1
        return counts


class ParserManager:
    def __init__(
        self,
        repo_root: str | Path | None = None,
        detector: Optional[Callable[[Path], Optional[str]]] = None,
        extractor_options: Optional[dict[str, Any]] = None,
        budget: Optional[ExtractionBudget] = None,
    ) -> None:
        # With a budget, parse_repository extracts every file in a worker process that is killed when the file's time is
        # spent (see isolation.py). Without one, extraction runs in this process, as before.
        self.budget = budget
        self._custom_extractors = False
        self.repo_root = Path(repo_root).resolve() if repo_root else None
        self.detector = detector
        self.extractor_options = dict(extractor_options or {})
        self.extension_map = dict(LANGUAGE_EXTENSIONS)
        self.extractor_specs = dict(EXTRACTOR_CLASSES)
        self._instances: dict[str, BaseExtractor] = {}
        self._unavailable: dict[str, str] = {}

    # ---------------------------------------------------------- registry

    def register(self, extractor: BaseExtractor,
                 extensions: Optional[Iterable[str]] = None) -> None:
        language = extractor.language
        if not language:
            raise ValueError("extractor.language must be set")
        self._custom_extractors = True                 # a worker process cannot be given this instance
        self._instances[language] = extractor
        self._unavailable.pop(language, None)
        for ext in extensions or extractor.extensions:
            self.extension_map[ext.lower()] = language

    @property
    def supported_languages(self) -> list[str]:
        names = set(self.extractor_specs) | set(self._instances)
        return sorted(n for n in names if self.get_extractor(n) is not None)

    def unavailable_reason(self, language: str) -> Optional[str]:
        return self._unavailable.get(language)

    def get_extractor(self, language: str) -> Optional[BaseExtractor]:
        if language in self._instances:
            return self._instances[language]
        if language in self._unavailable:
            return None
        spec = self.extractor_specs.get(language)
        if spec is None:
            self._unavailable[language] = "no extractor registered"
            return None
        try:
            module_name, class_name = spec.split(":")
            module = importlib.import_module(module_name, package=__package__)
            instance = self._instantiate(getattr(module, class_name))
        except Exception as exc:
            self._unavailable[language] = f"{type(exc).__name__}: {exc}"
            logger.info("Extractor for %s unavailable (%s)", language,
                        self._unavailable[language])
            return None
        self._instances[language] = instance
        return instance

    def _instantiate(self, cls: type[BaseExtractor]) -> BaseExtractor:
        options: dict[str, Any] = {"repo_root": self.repo_root}
        options.update(self.extractor_options)
        params = inspect.signature(cls.__init__).parameters
        takes_any = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs = {k: v for k, v in options.items()
                  if v is not None and (takes_any or k in params)}
        from app.services.parser.extractors.crosslang.attach import attach
        return attach(cls(**kwargs))                       # cross-language facts (docs/17, sections 7-8) for the languages that have them

    # ---------------------------------------------------------- detection

    def detect_language(self, file_path: str | Path) -> Optional[str]:
        path = Path(file_path)
        if self.detector is not None:
            return self.detector(path)
        return self.extension_map.get(path.suffix.lower())

    # ---------------------------------------------------------- parsing

    def parse_file(self, file_path: str | Path) -> Optional[FileInfo]:
        """FileInfo, or None if the language is unknown / has no extractor."""
        path = Path(file_path)
        language = self.detect_language(path)
        if language is None or self.get_extractor(language) is None:
            return None
        return self._parse(path, language, self.repo_root or path.parent.resolve())

    def iter_repository(
        self,
        root: str | Path | None = None,
        languages: Optional[Iterable[str]] = None,
        ignore_dirs: Iterable[str] = IGNORED_DIRECTORIES,
    ) -> Iterator[FileInfo]:
        """Stream FileInfo per parseable file (use for chunked processing)."""
        base = self._base(root)
        parseable, _, _ = self._plan(base, languages, ignore_dirs)
        for path, language in parseable:
            yield self._parse(path, language, base)

    def parse_repository(
        self,
        root: str | Path | None = None,
        languages: Optional[Iterable[str]] = None,
        ignore_dirs: Iterable[str] = IGNORED_DIRECTORIES,
        only: Optional[Iterable[str]] = None,
    ) -> ParseResult:
        """`only`: relative paths to extract (an incremental delta); everything else is discovered but not parsed."""
        base = self._base(root)
        parseable, unsupported, reasons = self._plan(base, languages, ignore_dirs)
        if only is not None:
            wanted = set(only)
            parseable = [(p, l) for p, l in parseable if self._rel(p, base) in wanted]
        result = ParseResult(repository_path=str(base), unsupported=unsupported,
                             unavailable_languages=reasons)
        if self.budget is None:
            for path, language in parseable:
                result.files.append(self._parse(path, language, base))
            return result
        if self._custom_extractors or self.extractor_specs != EXTRACTOR_CLASSES:
            raise ValueError("an extraction budget needs the default extractors: a worker process cannot be given "
                             "extractors registered in this one")
        with IsolatedExtractor(self.budget, base, self.extractor_options) as isolated:
            result.files = isolated.extract_many(parseable)
            result.extraction = dict(vars(isolated.stats), isolated=True, timeout_seconds=self.budget.timeout_seconds,
                                     workers=self.budget.workers)
        for info, (path, language) in zip(result.files, parseable):
            if not info.language:
                info.language = language
        return result

    # ---------------------------------------------------------- internals

    def plan(self, root: str | Path | None = None, languages=None, ignore_dirs: Iterable[str] = IGNORED_DIRECTORIES):
        """Discovery only, no parsing: (files to extract as (path, language), unsupported paths, reasons)."""
        return self._plan(self._base(root), languages, ignore_dirs)

    def relative(self, path: Path, root: str | Path | None = None) -> str:
        return self._rel(path, self._base(root))

    def _base(self, root: str | Path | None) -> Path:
        base = Path(root).resolve() if root else self.repo_root
        if base is None:
            raise ValueError("pass root= or construct ParserManager(repo_root=...)")
        return base

    def _plan(self, base: Path, languages, ignore_dirs):
        wanted = set(languages) if languages is not None else None
        parseable: list[tuple[Path, str]] = []
        unsupported: list[str] = []
        reasons: dict[str, str] = {}
        for path in discover_files(base, ignore_dirs, is_candidate=self.detect_language):
            language = self.detect_language(path)
            if wanted is not None and language not in wanted:
                continue
            if self.get_extractor(language) is None:
                unsupported.append(self._rel(path, base))
                reasons[language] = self.unavailable_reason(language) or "unknown reason"
            else:
                parseable.append((path, language))
        return parseable, unsupported, reasons

    def _parse(self, path: Path, language: str, base: Path) -> FileInfo:
        extractor = self.get_extractor(language)
        try:
            info = extractor.extract(path)
        except Exception as exc:     # extractor bug must not stop the run
            logger.exception("Extractor %s failed on %s", language, path)
            info = extractor._failure(path, f"{type(exc).__name__}: {exc}")
        if not info.language:
            info.language = language
        if not info.relative_path or Path(info.relative_path).is_absolute():
            info.relative_path = self._rel(path, base)
        return info

    @staticmethod
    def _rel(path: Path, base: Path) -> str:
        try:
            return path.resolve().relative_to(base).as_posix()
        except (ValueError, OSError):
            return path.as_posix()
        
        
        
# Selects the appropriate extractor and coordinates parsing.        

# 1. iter_repository() discovers files recursively.
# 2. detect_language() identifies the programming language.
# 3. get_extractor() loads the appropriate extractor.
# 4. extractor.extract(path) generates a FileInfo object.
# 5. parse_repository() collects all extracted FileInfo objects into a ParseResult.