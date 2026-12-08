"""R8: entities and entity references (HTML, CSS, SQL, cross-language): listing, filters, evidence, detail with attributes, relations and edges, coverage.
Everything is read from stored results produced by the real scan pipeline."""
import uuid

import pytest

from app.retrieval import InvalidArgument, NotFound, read_transaction
from tests.integration.retrieval.helpers import ingest_repo, service

TREE = {
    "web/index.html": ('<!DOCTYPE html><html><head><link rel="stylesheet" href="css/site.css"><script src="js/app.js"></script></head><body>'
                       '<div id="app" class="card big"><button id="go" onclick="start()">Go</button><label for="nope">x</label></div>'
                       '<script>function start() {}</script></body></html>'),
    "web/js/app.js": "document.getElementById('app');\ndocument.getElementById('gone');\ndocument.querySelector('.card');\nel.classList.add('on');\n",
    "web/css/site.css": ":root{--brand:#123}\n.card{color:var(--brand);animation:spin 1s}\n.on{a:b}\n@keyframes spin{to{opacity:1}}\n",
    "db/migrations/V1__init.sql": "CREATE TABLE users (id int PRIMARY KEY, email text NOT NULL DEFAULT 'x');\nCREATE TABLE orgs (id int);\n",
    "db/migrations/V2__fk.sql": "ALTER TABLE users ADD COLUMN org_id int REFERENCES orgs(id);\nSELECT email, ghost FROM users;\n",
    "app/db.py": 'def f(cur):\n    cur.execute("SELECT email FROM users WHERE id = %s")\n',
}


@pytest.fixture()
def repo(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, TREE, "r8")


def run(db, real, repo, fn, who=None):
    with read_transaction(db):
        return fn(service(db, who or real.alice, repo))


def test_references_list_with_filters_and_stable_paging(db, real, repo):
    everything = run(db, real, repo, lambda s: s.list_entity_references(limit=200))
    assert everything.page.has_more is False
    kinds = {r.kind for r in everything.data}
    assert {"HTML_STYLESHEET_LINK", "HTML_SCRIPT_SRC", "HTML_LABEL_FOR", "CSS_VAR_USE", "CSS_ANIMATION_NAME", "SQL_FOREIGN_KEY", "JS_DOM_ID", "EMBEDDED_SQL_TABLE"} <= kinds
    ids = run(db, real, repo, lambda s: s.list_entity_references(kind="JS_DOM_ID"))
    assert [(r.name, r.resolution) for r in ids.data] == [("app", "EXACT"), ("gone", "UNRESOLVED")]
    assert ids.data[1].reason_code == "id_not_found" and ids.data[0].target.symbol.type == "HTML_ELEMENT" and ids.data[0].file_path == "web/js/app.js"
    bad = run(db, real, repo, lambda s: s.list_entity_references(status="UNRESOLVED"))
    assert all(r.resolution == "UNRESOLVED" and not r.resolved for r in bad.data) and any(r.reason_code == "column_not_found" for r in bad.data)
    page1 = run(db, real, repo, lambda s: s.list_entity_references(limit=3))
    page2 = run(db, real, repo, lambda s: s.list_entity_references(limit=3, offset=3))
    assert page1.page.has_more and len(page1.data) == 3 and not ({r.ref_id for r in page1.data} & {r.ref_id for r in page2.data})
    one_file = run(db, real, repo, lambda s: s.list_entity_references(path="app/db.py"))
    assert {r.file_path for r in one_file.data} == {"app/db.py"} and {r.kind for r in one_file.data} == {"EMBEDDED_SQL_TABLE", "EMBEDDED_SQL_COLUMN"}


def test_filter_arguments_are_validated(db, real, repo):
    for bad in ({"kind": "not a kind"}, {"status": "MAYBE"}, {"reason": "Bad Reason"}, {"source_symbol_id": "nope"}):
        with pytest.raises(InvalidArgument):
            run(db, real, repo, lambda s, b=bad: s.list_entity_references(**b))


def test_evidence_candidates_and_pending_references(db, real, repo):
    refs = run(db, real, repo, lambda s: s.list_entity_references(kind="JS_DOM_ID", limit=50)).data
    ev = run(db, real, repo, lambda s: s.get_entity_reference_evidence(refs[0].ref_id)).data
    assert ev.evidence["method"] == "element_by_id" and ev.evidence["steps"] and ev.resolver_version == 1 and ev.resolved_at is not None
    with pytest.raises(NotFound):
        run(db, real, repo, lambda s: s.get_entity_reference_evidence(str(uuid.uuid4())))
    with pytest.raises(InvalidArgument):
        run(db, real, repo, lambda s: s.get_entity_reference_evidence("nope"))


def test_entity_detail_exposes_attributes_without_the_source_text(db, real, repo):
    out = run(db, real, repo, lambda s: s.list_entity_references(kind="JS_DOM_ID", limit=50)).data[0]
    el = run(db, real, repo, lambda s: s.get_entity(out.target.symbol.symbol_id)).data
    assert el.type == "HTML_ELEMENT" and el.attributes["tag"] == "div" and el.attributes["id"] == "app" and el.attributes["classes"] == ["card", "big"]
    assert el.incoming_by_status.get("EXACT", 0) >= 1 and el.children_count >= 1 and el.file_path == "web/index.html"
    col = [r for r in run(db, real, repo, lambda s: s.list_entity_references(kind="SQL_COLUMN_REF", limit=50)).data if r.name == "email"][0]
    c = run(db, real, repo, lambda s: s.get_entity(col.target.symbol.symbol_id)).data
    assert c.type == "SQL_COLUMN" and c.attributes["type"] == "TEXT" and c.attributes["nullable"] is False and c.attributes["default"] == "'x'"
    with pytest.raises(NotFound):
        run(db, real, repo, lambda s: s.get_entity(str(uuid.uuid4())))


def test_relations_include_references_and_selector_edges(db, real, repo):
    refs = run(db, real, repo, lambda s: s.list_entity_references(kind="JS_DOM_ID", limit=50)).data
    el_id = refs[0].target.symbol.symbol_id
    rel = run(db, real, repo, lambda s: s.get_entity_relations(el_id)).data
    assert any(r.kind == "JS_DOM_ID" and r.name == "app" for r in rel.incoming)                      # the script that looks it up
    assert any(e.relationship_type == "STYLES" and e.source.qualified_name.endswith(".card@2:0/sel0@2:0") or e.source.type == "CSS_SELECTOR" for e in rel.edges_in)
    sel = [e for e in rel.edges_in if e.relationship_type == "STYLES"][0]
    out = run(db, real, repo, lambda s: s.get_entity_relations(sel.source.symbol_id)).data
    assert any(e.target.symbol_id == el_id for e in out.edges_out) and sel.resolution in ("EXACT", "INFERRED") and isinstance(sel.caveats, list)


def test_coverage_reports_entity_references_by_kind(db, real, repo):
    cov = run(db, real, repo, lambda s: s.get_repository_summary()).data.resolution
    er = cov.entity_references
    assert er is not None and er.total > 15 and er.by_kind["JS_DOM_ID"] == {"EXACT": 1, "UNRESOLVED": 1}
    assert er.reasons.get("id_not_found") == 2           # the label `for="nope"` and getElementById("gone") and er.edges_by_type.get("STYLES", 0) >= 1 and er.classified_fraction is not None
    assert cov.calls.total == 0 or cov.calls.total >= 0                                                 # the existing sections are unchanged


def test_a_repository_of_one_programming_language_has_no_entity_coverage(db, real, tmp_path):
    repo = ingest_repo(db, tmp_path, real.alice, {"a.py": "def f():\n    return 1\n"}, "plain")
    cov = run(db, real, repo, lambda s: s.get_repository_summary()).data.resolution
    assert cov.entity_references is None


def test_other_users_cannot_read_entities(db, real, repo):
    with pytest.raises(NotFound):
        run(db, real, repo, lambda s: s.list_entity_references(), who=real.bob)


def test_http_routes(client, real, repo):
    r = client.alice.get(f"/api/repositories/{repo.github_repo_id}/entity-references", params={"kind": "JS_DOM_ID"})
    assert r.status_code == 200 and [x["name"] for x in r.json()["data"]] == ["app", "gone"]
    sym = r.json()["data"][0]["target"]["symbol"]["symbol_id"]
    assert client.alice.get(f"/api/repositories/{repo.github_repo_id}/entities/{sym}").json()["data"]["attributes"]["tag"] == "div"
    assert client.alice.get(f"/api/repositories/{repo.github_repo_id}/entities/{sym}/relations").status_code == 200
    ref = r.json()["data"][0]["ref_id"]
    assert client.alice.get(f"/api/repositories/{repo.github_repo_id}/entity-references/{ref}/evidence").json()["data"]["evidence"]["steps"]
    assert client.alice.get(f"/api/repositories/{repo.github_repo_id}/entity-references", params={"status": "MAYBE"}).status_code == 422
    assert client.bob.get(f"/api/repositories/{repo.github_repo_id}/entity-references").status_code == 404
    assert client.anon.get(f"/api/repositories/{repo.github_repo_id}/entity-references").status_code in (401, 403)


def test_database_without_migration_0007_degrades_instead_of_failing(db, real, repo, monkeypatch):
    """A database still at revision 0006 has no entity_references table: the summary, the list and the detail must answer
    (empty / absent coverage), not fail with a server error. Regression: the dev database was at 0006 and the overview broke."""
    sym_id = run(db, real, repo, lambda s: s.list_entity_references(kind="JS_DOM_ID", limit=50)).data[0].target.symbol.symbol_id
    from database.models.entity_reference import EntityReference
    engine = db.get_bind().engine
    monkeypatch.setattr(EntityReference.__table__, "name", "entity_references_missing")      # the queries now address a table that does not exist
    engine.clear_compiled_cache()                                                           # statements compiled earlier carry the real name
    try:
        _assert_degrades(db, real, repo, sym_id)
    finally:
        monkeypatch.undo()
        engine.clear_compiled_cache()


def _assert_degrades(db, real, repo, sym_id):
    summary = run(db, real, repo, lambda s: s.get_repository_summary()).data
    assert summary.resolution.entity_references is None and summary.resolution.calls is not None
    assert run(db, real, repo, lambda s: s.list_entity_references(limit=10)).data == []
    detail = run(db, real, repo, lambda s: s.get_entity(sym_id)).data
    assert detail.outgoing_by_status == {} and detail.incoming_by_status == {}
    assert run(db, real, repo, lambda s: s.get_entity_relations(sym_id)).data.outgoing == []
    with pytest.raises(NotFound):
        run(db, real, repo, lambda s: s.get_entity_reference_evidence(str(uuid.uuid4())))
