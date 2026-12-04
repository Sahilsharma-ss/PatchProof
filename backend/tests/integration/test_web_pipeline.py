"""HTML through the real pipeline: scan -> persist -> resolve -> stored rows; incremental == full; isolation; versions."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from app.resolution.service import resolve_snapshot
from app.resolution.web.resolver import WebResolver
from database.models import EntityReference, File, Symbol

from .refs_state import differential, fresh_full_refs_state, step_incremental_refs, stored_refs_state
from .test_resolution_incremental import write_tree
from .test_schema_v2 import count, make_main, scan

BASE = {
    "site/index.html": ('<!DOCTYPE html><html><head><script src="js/app.js"></script><script src="js/gone.js"></script></head>'
                        '<body><a href="#a">a</a><a href="about.html#team">t</a><h1 id="a">A</h1><label for="n">N</label>'
                        '<input id="n"><img src="img/logo.png"></body></html>'),
    "site/about.html": '<h2 id="team">Team</h2><a href="index.html">home</a>',
    "site/js/app.js": "var a = 1;\n",
    "site/img/logo.png": "png",
}
VARIANTS = {
    "site/index.html": [BASE["site/index.html"],
                        '<script src="js/app.js"></script><a href="#b">b</a><h1 id="b">B</h1><h1 id="b">B2</h1>',
                        '<a href="about.html#team">t</a><img src="img/logo.png"><a href="#a">a</a>',
                        '<div><a href="#a">a</a></p></section><h1 id="a">A</h1><</div>', None],
    "site/about.html": [BASE["site/about.html"], '<h2 id="crew">Crew</h2>', '<h2 id="team">T</h2><h2 id="team">T2</h2>', None],
    "site/js/app.js": [BASE["site/js/app.js"], None],
    "site/img/logo.png": [BASE["site/img/logo.png"], None],
}
EXTRAS = {"site/js/gone.js": "var g;\n", "site/other.html": '<h1 id="a">dup across docs</h1>', "site/img/Logo.png": "x"}


def edit(rng, current):
    kind = rng.choice(["edit", "edit", "edit", "add", "remove_extra"])
    if kind == "edit":
        path = rng.choice(sorted(VARIANTS))
        current[path] = rng.choice(VARIANTS[path])
        return "edit", path
    if kind == "add":
        path = rng.choice(sorted(EXTRAS))
        current[path] = EXTRAS[path]
        return "add", path
    present = [p for p in EXTRAS if current.get(p)]
    if present:
        path = rng.choice(sorted(present))
        current[path] = None
        return "remove", path
    return "noop", ""


@pytest.mark.parametrize("seed", range(10))
def test_html_incremental_equals_full_after_random_edits(db, make_repo, tmp_path, seed):
    differential(db, make_repo, tmp_path, BASE, edit, seed)


def project(db, make_repo, tmp_path):
    root = tmp_path / "tree"
    write_tree(root, dict(BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental_refs(db, repo, snap, root)
    return repo, snap, root


def test_scan_stores_entities_references_and_resolves_them(db, make_repo, tmp_path):
    repo, snap, _ = project(db, make_repo, tmp_path)
    assert count(db, EntityReference, repo_id=repo, resolution="PENDING") == 0
    assert db.scalar(select(File.language).where(File.repo_id == repo, File.file_path == "site/img/logo.png")) == "asset"
    elems = db.scalar(select(text("count(*)")).select_from(Symbol).where(Symbol.repo_id == repo, Symbol.symbol_type.like("HTML_%")))
    assert elems > 8
    row = db.scalar(select(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_kind == "HTML_SCRIPT_SRC",
                                                  EntityReference.ref_name == "js/app.js"))
    assert row.resolution == "EXACT" and row.target_file_id is not None and row.line_number == 1
    gone = db.scalar(select(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_name == "js/gone.js"))
    assert gone.resolution == "UNRESOLVED" and gone.reason_code == "resource_not_found"


def test_adding_the_missing_script_resolves_the_reference_without_touching_other_rows(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "site/js/gone.js").write_text("var g;\n")
    _, out = step_incremental_refs(db, repo, snap, root)
    gone = db.scalar(select(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_name == "js/gone.js"))
    assert gone.resolution == "EXACT"
    assert out.resolvers["web"].refs_write.changed == 1


def test_an_unchanged_rescan_re_resolves_nothing(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    stats, out = step_incremental_refs(db, repo, snap, root)
    st = out.resolvers["web"]
    assert (stats.changed, st.dirty_files, st.refs_write.changed) == ([], 0, 0)


def test_deleting_a_target_leaves_no_stale_link(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "site/about.html").unlink()
    step_incremental_refs(db, repo, snap, root)
    rows = db.scalars(select(EntityReference).where(EntityReference.repo_id == repo,
                                                    EntityReference.ref_kind.in_(["HTML_ANCHOR_HREF", "HTML_FRAGMENT"]),
                                                    EntityReference.ref_name.in_(["about.html#team", "team"]))).all()
    assert rows and all(r.resolution == "UNRESOLVED" and r.target_file_id is None and r.target_symbol_id is None for r in rows)


def test_a_new_resolver_version_re_resolves_everything(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    monkeypatch.setattr(WebResolver, "version", WebResolver.version + 1)
    _, out = step_incremental_refs(db, repo, snap, root)
    assert out.resolvers["web"].refs_write.changed == count(db, EntityReference, repo_id=repo)


def test_a_new_parser_version_re_extracts_unchanged_files(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    from app.services.parser import versions
    monkeypatch.setitem(versions.PARSER_VERSIONS, "html", versions.PARSER_VERSIONS["html"] + 1)
    stats, _ = step_incremental_refs(db, repo, snap, root)
    assert stats.reparsed_for_parser == 2


def test_repositories_are_isolated(db, make_repo, tmp_path):
    a, _, _ = project(db, make_repo, tmp_path / "a")
    b, _, _ = project(db, make_repo, tmp_path / "b")
    other = db.scalars(select(EntityReference.target_file_id).where(EntityReference.repo_id == b,
                                                                    EntityReference.target_file_id.is_not(None))).all()
    own_files = set(db.scalars(select(File.file_id).where(File.repo_id == b)))
    assert other and set(other) <= own_files
    sym_targets = db.scalars(select(EntityReference.target_symbol_id).where(EntityReference.repo_id == a,
                                                                            EntityReference.target_symbol_id.is_not(None))).all()
    own_syms = set(db.scalars(select(Symbol.symbol_id).where(Symbol.repo_id == a)))
    assert sym_targets and set(sym_targets) <= own_syms
