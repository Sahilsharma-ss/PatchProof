"""
A repository indexed on another machine: the database has its rows but this machine has no clone. With the commit-pinned
partial clone, retrieval (and so the agents) reads the exact indexed bytes; without it, SOURCE_UNAVAILABLE (CLONE_MISSING)
as before. The "remote" is the original clone, served over file:// (no network).
"""
from __future__ import annotations

import subprocess

import pytest
from sqlalchemy import text

from app.agents.context.pinned import PinnedPr
from app.retrieval import SourceUnavailable, system_access
from tests.integration.retrieval.test_pr_retrieval import prw  # noqa: F401


def _access(w):
    with w.sf() as s:
        a = system_access(s, w.repo_id, reason="partial clone test")
        s.rollback()
    return a


@pytest.fixture()
def elsewhere(prw, tmp_path, monkeypatch):           # noqa: F811
    for k, v in (("uploadpack.allowFilter", "true"), ("uploadpack.allowAnySHA1InWant", "true")):
        subprocess.run(["git", "-C", str(prw.clone), "config", k, v], check=True)
    prw.db.rollback()
    prw.db.execute(text("UPDATE repositories SET clone_url = :u WHERE repo_id = :r"), {"u": f"file://{prw.clone}", "r": prw.repo_id})
    prw.db.commit()
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "another-machine"))   # no clone here
    monkeypatch.setenv("PATCHPROOF_SOURCE_FETCH_ALLOW_FILE", "1")
    return prw


def test_without_the_fallback_the_source_is_unavailable(elsewhere, monkeypatch):
    monkeypatch.setenv("PATCHPROOF_SOURCE_FETCH", "off")
    pinned = PinnedPr.pin(_access(elsewhere), 1, session_factory=elsewhere.sf)
    with pinned.read() as v, pytest.raises(SourceUnavailable) as e:
        v.pr.get_file_source("pricing.py")
    assert e.value.details["reason"] == "CLONE_MISSING"


def test_the_pinned_pr_and_base_are_read_from_a_partial_clone(elsewhere, monkeypatch, tmp_path):
    monkeypatch.setenv("PATCHPROOF_SOURCE_FETCH", "on-demand")
    pinned = PinnedPr.pin(_access(elsewhere), 1, session_factory=elsewhere.sf)
    with pinned.read() as v:
        pr = v.pr.get_file_source("pricing.py").data.text
        base = v.base.get_file_source("pricing.py").data.text
        unchanged = v.pr.get_file_source("checkout.py").data.text          # an unchanged file, from the base commit
    assert "rounding=True" in pr and "rounding" not in base and "apply_discount(price, 10)" in unchanged
    store = tmp_path / "another-machine" / ".partial-objects"
    assert store.exists() and not (tmp_path / "another-machine" / elsewhere.repo.full_name / ".git").exists()


def test_the_logic_agent_reads_source_of_a_repository_indexed_elsewhere(elsewhere, monkeypatch):
    from app.agents.context import build_initial_context
    from app.agents.context.budget import ContextBudget
    monkeypatch.setenv("PATCHPROOF_SOURCE_FETCH", "on-demand")
    ctx = build_initial_context(PinnedPr.pin(_access(elsewhere), 1, session_factory=elsewhere.sf), ContextBudget())
    assert ctx.stats()["source_errors"] == [] and "rounding=True" in ctx.text
