"""HTML + CSS through the real pipeline: incremental == fresh full resolution after random edits that cross the
document/stylesheet boundary (links, imports, definitions, selectors, element changes, added/removed documents)."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from database.models import EntityReference, Relationship

from .refs_state import differential, step_incremental_refs
from .test_resolution_incremental import write_tree
from .test_schema_v2 import count, make_main

BASE = {
    "site/index.html": ('<!DOCTYPE html><html><head><link rel="stylesheet" href="css/site.css"><style>.inline{color:var(--brand)}</style>'
                        '</head><body><div class="card big" id="c1"><h1 class="title">T</h1><a class="link" href="#c1">x</a></div>'
                        '<p class="inline">i</p></body></html>'),
    "site/about.html": '<link rel="stylesheet" href="css/site.css"><link rel="stylesheet" href="css/theme.css"><div class="card"></div>',
    "site/css/site.css": ('@import "base.css";\n.card{color:var(--brand);animation:fade 1s}\n.card .title{font-family:Brand}\n'
                          '.link:hover{background:url(../img/a.png)}\n@keyframes fade{to{opacity:1}}\n'),
    "site/css/base.css": ":root{--brand:#123}\nbody{margin:0}\n@font-face{font-family:Brand;src:url(../fonts/b.woff2)}\n",
    "site/css/theme.css": ":root{--brand:#456}\n.big{x:y}\n",
    "site/img/a.png": "png", "site/fonts/b.woff2": "font",
}
VARIANTS = {
    "site/index.html": [BASE["site/index.html"],
                        '<link rel="stylesheet" href="css/site.css"><div class="card"><h1 class="title"></h1></div>',
                        '<link rel="stylesheet" href="css/theme.css"><div class="card big"><a class="link"></a></div>',
                        '<div class="card"></div>', None],
    "site/about.html": [BASE["site/about.html"], '<link rel="stylesheet" href="css/site.css" media="print"><div class="card"></div>',
                        '<div class="big"></div>', None],
    "site/css/site.css": [BASE["site/css/site.css"], ".card{color:var(--missing)}\n", ".card{color:var(--brand)}\n.card{animation:slide 1s}\n",
                          '@import "theme.css";\n.card{color:var(--brand)}\n', '.card{{{ x\n.big{a:b}\n', None],
    "site/css/base.css": [BASE["site/css/base.css"], ":root{--other:1}\n", ":root{--brand:red}\n:root{--brand:blue}\n", None],
    "site/css/theme.css": [BASE["site/css/theme.css"], ".big{x:y}\n", None],
    "site/img/a.png": [BASE["site/img/a.png"], None],
    "site/fonts/b.woff2": [BASE["site/fonts/b.woff2"], None],
}
EXTRAS = {
    "site/other.html": '<link rel="stylesheet" href="css/site.css"><div class="card"><h1 class="title"></h1></div>',
    "site/css/extra.css": ":root{--brand:#999}\n",
    "site/css/Base.css": "x{}\n",
    "site/help.html": '<link rel="stylesheet" href="css/extra.css"><link rel="stylesheet" href="css/site.css">',
}


def edit(rng, current):
    kind = rng.choice(["edit", "edit", "edit", "edit", "add", "remove_extra"])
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


@pytest.mark.parametrize("seed", range(16))
def test_web_incremental_equals_full_after_random_edits(db, make_repo, tmp_path, seed):
    differential(db, make_repo, tmp_path, BASE, edit, seed, steps=8)


def project(db, make_repo, tmp_path):
    root = tmp_path / "tree"
    write_tree(root, dict(BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental_refs(db, repo, snap, root)
    return repo, snap, root


def styles(db, repo):
    return db.scalar(select(text("count(*)")).select_from(Relationship).where(
        Relationship.repo_id == repo, Relationship.relationship_type == "STYLES"))


def test_selector_edges_are_stored_and_every_reference_is_resolved(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    # hand-counted: .card x2 (index, about), .card .title, .link:hover, :root, body, .inline
    assert styles(db, repo) == 7 and count(db, EntityReference, repo_id=repo, resolution="PENDING") == 0
    e = db.scalar(select(Relationship).where(Relationship.repo_id == repo, Relationship.relationship_type == "STYLES"))
    assert e.evidence["method"] == "selector_match" and e.resolver_version == 1 and e.resolution in ("EXACT", "INFERRED")


def test_a_new_document_that_loads_a_sheet_adds_edges_without_touching_the_sheet(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    before = styles(db, repo)
    (root / "site/other.html").write_text(EXTRAS["site/other.html"])
    _, out = step_incremental_refs(db, repo, snap, root)
    assert styles(db, repo) > before
    assert out.resolvers["web"].edges_write.added >= 2


def test_removing_an_element_removes_its_edges(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    before = styles(db, repo)
    (root / "site/index.html").write_text('<link rel="stylesheet" href="css/site.css"><p>no cards</p>')
    step_incremental_refs(db, repo, snap, root)
    assert styles(db, repo) < before
    dangling = db.scalar(text("SELECT count(*) FROM relationships r LEFT JOIN symbols s ON s.symbol_id = r.target_symbol_id "
                              "WHERE r.repo_id = :r AND r.relationship_type = 'STYLES' AND s.symbol_id IS NULL"), {"r": repo})
    assert dangling == 0


def test_changing_a_definition_re_resolves_its_users_in_other_files(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "site/css/base.css").write_text(":root{--other:1}\n")
    step_incremental_refs(db, repo, snap, root)
    r = db.scalar(select(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_kind == "CSS_VAR_USE",
                                                EntityReference.ref_name == "--brand", EntityReference.line_number == 2))
    # --brand is still defined by theme.css (loaded by about.html together with site.css): the base.css definition is gone
    assert r.resolution in ("INFERRED", "UNRESOLVED") and (r.resolution != "EXACT")


def test_stale_resolver_version_re_resolves_edges(db, make_repo, tmp_path, monkeypatch):
    from app.resolution.web.resolver import WebResolver
    repo, snap, root = project(db, make_repo, tmp_path)
    monkeypatch.setattr(WebResolver, "version", WebResolver.version + 1)
    _, out = step_incremental_refs(db, repo, snap, root)
    assert out.resolvers["web"].edges_write.updated == styles(db, repo)
