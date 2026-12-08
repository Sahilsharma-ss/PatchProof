"""
Extensibility proof, part 1 (no database): a language that exists only in this test is run through the shared
benchmark harness and resolver registry with ZERO changes to shared code. Part 2 (tests/integration/
test_extensibility_toy.py) does the same through persistence, orchestration and retrieval. Part 3 is a static
check that shared modules stay free of language-specific code.
"""
from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

import pytest

from app.resolution import registry
from tests.support.toy_language import TOY_BENCHMARK

from .harness.baseline import name_only
from .harness.languages import LANGUAGES, register_language
from .harness.labels import parse_fixture_labels
from .harness.metrics import score
from .harness.raw import load_facts
from .harness.resolver_predictor import resolver_predictor
from .harness.validate import validate
from .run import collect

TOY_FILES = {
    "a.toy": """
        import b            //=> import b | internal b.toy exact
        import json         //=> import json | external third_party json
        def main
        call helper         //=> helper | internal a.toy::helper exact
        call b.util         //=> b.util | internal b.toy::util exact
        call missing        //=> missing | unresolvable name_not_found
        call json.dumps     //=> json.dumps | external third_party json.dumps
        def helper
    """,
    "b.toy": """
        def util
        def dup
        def dup
    """,
    "c.toy": """
        import b            //=> import b | internal b.toy exact
        call dup            //=> dup | unresolvable toy_duplicate
    """,
    "d.toy": """
        import b            //=> import b | internal b.toy exact
        import e            //=> import e | internal e.toy exact
        call util           //=> util | ambiguous b.toy::util, e.toy::util
    """,
    "e.toy": """
        def util
    """,
}


@pytest.fixture()
def toy(tmp_path, monkeypatch):
    root = tmp_path / "fixtures" / "toy" / "basic"
    root.mkdir(parents=True)
    for name, text in TOY_FILES.items():
        (root / name).write_text(textwrap.dedent(text))
    monkeypatch.setitem(LANGUAGES, "toy", TOY_BENCHMARK)
    monkeypatch.setitem(registry.RESOLVER_CLASSES, "toy", "tests.support.toy_language:ToyResolver")
    return root


def test_toy_fixtures_validate_with_the_shared_harness(toy):
    rep = validate(load_facts(toy, TOY_BENCHMARK), parse_fixture_labels(toy, TOY_BENCHMARK))
    assert rep.problems == []                                   # '//=>' marker, '.toy' files, toy extractor


def test_the_registered_toy_resolver_scores_perfectly_through_the_shared_predictor(toy):
    pairs, problems, missing = collect(resolver_predictor, lang=TOY_BENCHMARK, fixtures=[toy])
    assert problems == [] and missing == []
    m = score(pairs)
    assert m.n == len(pairs) == 11
    assert (m.fp_wrong, m.fp_overlink, m.fn) == (0, 0, 0) and m.precision == m.recall == 1.0
    assert m.ext_tp == 2 and m.ext_origin_ok == 2 and m.amb_labelled == 1 and m.amb_equal == 1
    assert {"toy_duplicate"} <= set(m.reasons)                   # the language's own reason code flowed through


def test_the_name_only_baseline_runs_on_the_new_language_unchanged(toy):
    pairs, problems, _ = collect(name_only, lang=TOY_BENCHMARK, fixtures=[toy])
    assert problems == []
    m = score(pairs)
    assert m.ext_tp == 0 and m.n > 0                             # it cannot classify externals, in any language


def test_the_cli_language_choices_come_from_the_registry(toy):
    from .run import main
    assert "toy" in LANGUAGES and "python" in LANGUAGES
    assert main(["--language", "python", "--predictor", "name-only", "--fixture", "shadowing"]) == 0


def test_a_language_without_a_resolver_fails_loudly_not_silently(tmp_path, monkeypatch):
    root = tmp_path / "fixtures" / "toy" / "x"
    root.mkdir(parents=True)
    (root / "a.toy").write_text("def f\ncall g\n")
    monkeypatch.delitem(registry.RESOLVER_CLASSES, "toy", raising=False)
    facts = load_facts(root, TOY_BENCHMARK)
    assert facts.sites
    with pytest.raises(LookupError):
        resolver_predictor(facts, facts.sites[0])


# ---------------------------------------------------------------------------- static independence

BACKEND = Path(__file__).resolve().parents[3]
LANGUAGE_PACKAGES = [p.name for p in (BACKEND / "app" / "resolution").iterdir() if p.is_dir() and (p / "__init__.py").exists()]
COMMON_MODULES = sorted((BACKEND / "app" / "resolution").glob("*.py"))
# Words that only make sense for one language. A shared module has no business mentioning them in code.
LANGUAGE_WORDS = re.compile(r"\b(python|javascript|typescript|java|golang|rust|cpp|nonlocal|metaclass|classmethod|staticmethod|"
                            r"stdlib|site-packages|pyproject|setup\.cfg|package\.json|tsconfig|pom\.xml)\b|\.pyi?\b|__init__\.py|__all__",
                            re.IGNORECASE)
# As identifiers only the language NAMES count: `classmethod` etc. are also ordinary Python used to write this framework.
LANGUAGE_NAMES = re.compile(r"\b(python|javascript|typescript|java|golang|rust|cpp)\b", re.IGNORECASE)
REGISTRATION_DATA = {"registry.py"}          # the one place a language's resolver class is named, as a string


def _docstring_nodes(tree):
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                skip.add(id(body[0].value))
    return skip


def test_common_modules_do_not_import_a_language_package():
    assert LANGUAGE_PACKAGES, "expected at least the python package"
    for path in COMMON_MODULES:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [("." * node.level) + (node.module or "")] + [a.name for a in node.names]
            for n in names:
                parts = [p for p in re.split(r"[.]", n) if p]
                assert not (set(parts) & set(LANGUAGE_PACKAGES)), f"{path.name} imports a language package: {n}"


def test_common_modules_contain_no_language_specific_code():
    offenders = []
    for path in COMMON_MODULES:
        if path.name in REGISTRATION_DATA:
            continue
        tree = ast.parse(path.read_text())
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            text = None
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                text = node.value
                if LANGUAGE_WORDS.search(text):
                    offenders.append(f"{path.name}:{getattr(node, 'lineno', '?')}: {text!r}")
                continue
            elif isinstance(node, ast.Name):
                text = node.id
            elif isinstance(node, ast.Attribute):
                text = node.attr
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                text = node.name
            if text and LANGUAGE_NAMES.search(text):
                offenders.append(f"{path.name}:{getattr(node, 'lineno', '?')}: {text!r}")
    assert offenders == []


def test_shared_pipeline_code_never_names_a_language():
    """Persistence, orchestration and retrieval treat the language as data. Registries are the only exceptions."""
    shared = [BACKEND / "app/services/repository_persistence.py", BACKEND / "app/services/row_mapper.py",
              BACKEND / "app/services/parse_stage.py", BACKEND / "app/services/ingest.py",
              *sorted((BACKEND / "app/retrieval").rglob("*.py")), *sorted((BACKEND / "database").rglob("*.py"))]
    # API contract value kept for compatibility: `line_rule` is reported as "python" for the universal-newline rule.
    allowed = {("app/retrieval/schemas.py", "python"), ("app/retrieval/queries/source.py", "python")}
    names = re.compile(r"^(python|javascript|typescript|java|go|rust|cpp|c\+\+)$", re.IGNORECASE)
    offenders = []
    for path in shared:
        rel = path.relative_to(BACKEND).as_posix()
        tree = ast.parse(path.read_text())
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                if names.match(node.value) and (rel, node.value.lower()) not in allowed:
                    offenders.append(f"{rel}:{node.lineno}: {node.value!r}")
    assert offenders == []
