"""Startup dependency validation (docs/26): the server must not run with extractors it cannot load."""
import pytest

from app import dependency_check as dc
from app.services.parser.parser_manager import ParserManager


def lock(tmp_path, text):
    f = tmp_path / "lock.txt"
    f.write_text(text)
    return f


def test_pins_are_read_and_names_normalised(tmp_path):
    f = lock(tmp_path, "# c\nTree_Sitter==0.26.1\nsqlglot==30.37.0  # x\n-r other\nfoo>=1\n")
    assert dc.read_pins(f) == {"tree-sitter": "0.26.1", "sqlglot": "30.37.0"}


def test_missing_and_parser_defining_mismatches_are_errors_other_drift_is_a_warning(tmp_path):
    f = lock(tmp_path, "sqlglot==30.37.0\ntree-sitter==0.26.1\ntree-sitter-css==0.25.0\nclick==8.3.0\n")
    r = dc.check(f, installed={"tree-sitter": "0.27.0", "tree-sitter-css": "0.25.0", "click": "8.5.1"}, extractors=False)
    assert not r.ok
    assert "sqlglot==30.37.0 is not installed" in r.errors
    assert "tree-sitter is 0.27.0, pinned 0.26.1" in r.errors
    assert r.warnings == ["click is 8.5.1, pinned 8.3.0"]


def test_matching_environment_is_ok(tmp_path):
    f = lock(tmp_path, "click==8.3.0\n")
    assert dc.check(f, installed={"click": "8.3.0"}, extractors=False).ok


def test_the_real_environment_matches_the_lock_for_everything_that_defines_extraction():
    r = dc.check()
    assert r.ok, r.errors


def test_an_extractor_that_cannot_load_is_reported(monkeypatch):
    real = ParserManager.get_extractor

    def broken(self, language):
        if language == "javascript":
            self._unavailable[language] = "ModuleNotFoundError: No module named 'sqlglot'"
            return None
        return real(self, language)

    monkeypatch.setattr(ParserManager, "get_extractor", broken)
    r = dc.check()
    assert any("extractor 'javascript' cannot be loaded" in e for e in r.errors)
    assert not any("'cpp'" in e or "'go'" in e or "'rust'" in e for e in r.errors)       # registered but not implemented: ignored


def test_modes(monkeypatch):
    monkeypatch.setattr(dc, "check", lambda *a, **k: dc.Report(errors=["sqlglot==1 is not installed"], interpreter="/x/python"))
    with pytest.raises(dc.DependencyError, match="pip install -r requirements.txt -c requirements.lock.txt"):
        dc.enforce("strict")
    assert not dc.enforce("warn").ok                       # logged, not raised
    assert dc.enforce("off").ok
    with pytest.raises(dc.DependencyError):
        dc.enforce("sometimes")
    monkeypatch.delenv("DEPENDENCY_CHECK", raising=False)
    with pytest.raises(dc.DependencyError):                # strict is the default
        dc.enforce()


def test_health_reports_dependency_state():
    from fastapi.testclient import TestClient
    from app.main import app
    assert TestClient(app).get("/api/health").json() == {"status": "healthy", "dependencies": "ok"}
