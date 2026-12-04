"""
Benchmark language descriptors: everything the harness needs to know about one language, in one place.
Fixtures live in `fixtures/<descriptor name>/<fixture>/`. The metrics, label grammar, validator, baseline and
resolver adapter are language-independent; adding a language means registering one descriptor here (plus its
labelled fixtures), nothing else in the harness changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.services.parser.models.parser_models import FileInfo
from app.services.parser.parser_manager import ParserManager

FIXTURES_ROOT = Path(__file__).resolve().parent.parent / "fixtures"


@dataclass(frozen=True)
class BenchmarkLanguage:
    name: str                                    # also the fixtures sub-directory
    file_languages: tuple[str, ...]              # `FileInfo.language` values its extractor produces
    extensions: tuple[str, ...]                  # source files that may carry labels
    comment_marker: str                          # label marker inside a source comment, e.g. "#=>" or "//=>"
    parse: Callable[[Path], list[FileInfo]]      # the extractor, applied to one fixture directory

    @property
    def fixtures_dir(self) -> Path:
        return FIXTURES_ROOT / self.name


LANGUAGES: dict[str, BenchmarkLanguage] = {}


def register_language(lang: BenchmarkLanguage) -> BenchmarkLanguage:
    LANGUAGES[lang.name] = lang
    return lang


def language_of_fixture(fixture_dir: Path) -> BenchmarkLanguage:
    """Convention: fixtures/<language>/<fixture>/ . Pass the descriptor explicitly for fixtures elsewhere."""
    try:
        return LANGUAGES[fixture_dir.parent.name]
    except KeyError:
        raise ValueError(f"{fixture_dir} is not under fixtures/<registered language>/; pass `lang` explicitly") from None


def parser_manager_parse(*file_languages: str) -> Callable[[Path], list[FileInfo]]:
    """The repository's real extractors (ParserManager), restricted to these file languages."""
    def parse(root: Path) -> list[FileInfo]:
        result = ParserManager(repo_root=root).parse_repository()
        return [i for i in result.files if i.language in file_languages]
    return parse


PYTHON = register_language(BenchmarkLanguage(
    name="python", file_languages=("python",), extensions=(".py",), comment_marker="#=>",
    parse=parser_manager_parse("python")))


JAVASCRIPT = register_language(BenchmarkLanguage(
    name="javascript", file_languages=("javascript",), extensions=(".js", ".jsx", ".mjs", ".cjs"), comment_marker="//=>",
    parse=parser_manager_parse("javascript")))


TYPESCRIPT = register_language(BenchmarkLanguage(
    name="typescript", file_languages=("typescript",), extensions=(".ts", ".tsx", ".mts", ".cts"), comment_marker="//=>",
    parse=parser_manager_parse("typescript")))


JAVA = register_language(BenchmarkLanguage(
    name="java", file_languages=("java",), extensions=(".java",), comment_marker="//=>",
    parse=parser_manager_parse("java")))
