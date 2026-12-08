"""
Dependency graph (GET /graph): folder, file and symbol levels, built from STORED resolver results of the real scan pipeline.
Edges are resolved references only; external and unresolved references are counts on nodes, never edges.
"""
import pytest
from sqlalchemy import select

from app.retrieval import InvalidArgument, NotFound, read_transaction
from database.connection import SessionLocal
from database.models import FunctionCall, Symbol
from tests.integration.retrieval.helpers import add_file, add_pr_snapshot, ingest_repo, service, url

TREE = {
    "core/__init__.py": "",
    "core/base.py": "class Root:\n    def run(self):\n        return 1\n\n\ndef helper():\n    return 2\n",
    "core/util.py": "from core.base import helper\n\n\ndef twice():\n    return helper() + helper()\n",
    "app/__init__.py": "",
    "app/main.py": ("import os\nfrom core.base import Root\nfrom core.util import twice\n\n\nclass Child(Root):\n"
                    "    def run(self):\n        return twice()\n\n\ndef start():\n    os.getcwd()\n    mystery()\n"
                    "    return Child().run()\n\n\nstart()\n"),
    "app/cli.py": "from app.main import start\n\n\ndef cli():\n    return start()\n",
    "web/index.html": ('<html><head><link rel="stylesheet" href="style.css"></head>'
                       '<body><div id="box" class="card"></div><script src="app.js"></script></body></html>\n'),
    "web/style.css": ".card { color: red; }\n",
    "web/app.js": "document.getElementById('box');\n",
    "logo.png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
}


@pytest.fixture()
def repo(db, real, tmp_path):
    return ingest_repo(db, tmp_path, real.alice, TREE, "graph")


def run(db, real, repo, fn):
    with read_transaction(db):
        return fn(service(db, real.alice, repo))


def pairs(result):
    return {(e.source, e.target): e for e in result.edges}


def sid(svc, path, qname):
    return [s for s in svc.list_file_symbols(path).data.symbols if s.qualified_name == qname][0].symbol_id


# ------------------------------------------------------------------------------------------------ file level

def test_file_graph_has_one_edge_per_resolved_file_link_with_its_kinds(db, real, repo):
    g = run(db, real, repo, lambda svc: svc.get_graph("file").data)
    e = pairs(g)
    assert {"core/util.py", "core/base.py", "app/main.py", "app/cli.py"} <= {n.id for n in g.nodes}
    assert "logo.png" not in {n.id for n in g.nodes}                     # an asset with no language and no link
    assert set(e["core/util.py", "core/base.py"].kinds) == {"import", "call"}
    assert set(e["app/main.py", "core/util.py"].kinds) == {"import", "call"}
    assert set(e["app/cli.py", "app/main.py"].kinds) == {"import", "call"}
    assert {"import", "inherit"} <= set(e["app/main.py", "core/base.py"].kinds)
    assert ("web/index.html", "web/style.css") in e                      # stylesheet link and selector styling
    assert all(s != t for s, t in e)                                      # never a self edge
    for edge in g.edges:                                                  # confidence is the weakest status behind it
        assert edge.count == sum(edge.kinds.values()) == sum(edge.resolution.values())
        assert edge.confidence == ("INFERRED" if edge.resolution.get("INFERRED") else "EXACT")
    assert not g.truncated and g.total_nodes == len(g.nodes)


def test_external_and_unresolved_references_are_node_counts_not_edges(db, real, repo):
    g = run(db, real, repo, lambda svc: svc.get_graph("file").data)
    main = {n.id: n for n in g.nodes}["app/main.py"]
    assert main.external_refs >= 2                                        # import os, os.getcwd()
    assert main.unresolved_refs >= 1                                      # mystery()
    assert main.code_symbols >= 3                                         # Child, Child.run, start
    assert not any("os" in (e.source, e.target) for e in g.edges)


def test_file_import_edges_agree_with_the_file_dependencies_endpoint(db, real, repo):
    def go(svc):
        g = svc.get_graph("file", kinds="import").data
        expected = set()
        for n in g.nodes:
            for d in svc.get_file_dependencies(n.id, limit=200).data.dependencies:
                expected.add((n.id, d.file_path))
        return {(e.source, e.target) for e in g.edges}, expected
    graph_edges, endpoint_edges = run(db, real, repo, go)
    assert graph_edges == endpoint_edges and graph_edges


def test_focus_depth_and_direction(db, real, repo):
    def go(svc):
        return (svc.get_graph("file", focus="core/util.py", depth=1).data,
                svc.get_graph("file", focus="core/base.py", depth=2, direction="in", kinds="import").data,
                svc.get_graph("file", focus="app/cli.py", depth=3, direction="out", kinds="import").data)
    near, dependents, reach = run(db, real, repo, go)
    assert {n.id: n.distance for n in near.nodes} == {"core/util.py": 0, "core/base.py": 1, "app/main.py": 1}
    assert [n.id for n in near.nodes if n.focus] == ["core/util.py"]
    assert {n.id: n.distance for n in dependents.nodes} == {"core/base.py": 0, "core/util.py": 1, "app/main.py": 1,
                                                            "app/cli.py": 2}
    assert {n.id: n.distance for n in reach.nodes} == {"app/cli.py": 0, "app/main.py": 1, "core/base.py": 2,
                                                       "core/util.py": 2}


def test_max_nodes_truncates_visibly_and_keeps_the_nearest(db, real, repo):
    g = run(db, real, repo, lambda svc: svc.get_graph("file", focus="core/base.py", depth=3, direction="in",
                                                      kinds="import", max_nodes=2).data)
    assert g.truncated and g.total_nodes == 4 and len(g.nodes) == 2
    assert {n.distance for n in g.nodes} <= {0, 1} and any(n.focus for n in g.nodes)
    kept = {n.id for n in g.nodes}
    assert all(e.source in kept and e.target in kept for e in g.edges)


# ------------------------------------------------------------------------------------------------ folder level

def test_root_folder_view_rolls_file_links_up_to_top_level_folders(db, real, repo):
    g = run(db, real, repo, lambda svc: svc.get_graph("folder").data)
    nodes = {n.id: n for n in g.nodes}
    assert [n.id for n in g.nodes] == ["app", "core", "web", "logo.png"]          # folders first, then files
    assert nodes["app"].has_children and nodes["app"].file_count == 3 and nodes["logo.png"].kind == "file"
    e = pairs(g)
    assert set(e) == {("app", "core")}                                             # web links stay inside web
    file_level = run(db, real, repo, lambda svc: svc.get_graph("file").data)
    crossing = [x for x in file_level.edges if x.source.startswith("app/") and x.target.startswith("core/")]
    assert e["app", "core"].count == sum(x.count for x in crossing)
    assert all(n.outside_in == 0 and n.outside_out == 0 for n in g.nodes)


def test_nested_folder_view_counts_links_that_leave_the_folder(db, real, repo):
    def go(svc):
        return svc.get_graph("folder", focus="app").data, svc.get_graph("folder", focus="core/").data
    app_view, core_view = run(db, real, repo, go)
    nodes = {n.id: n for n in app_view.nodes}
    assert set(nodes) == {"app/__init__.py", "app/cli.py", "app/main.py"}
    assert set(pairs(app_view)) == {("app/cli.py", "app/main.py")}
    assert nodes["app/main.py"].outside_out > 0 and nodes["app/cli.py"].outside_out == 0
    core = {n.id: n for n in core_view.nodes}
    assert core["core/base.py"].outside_in > 0 and core_view.focus == "core"


# ------------------------------------------------------------------------------------------------ symbol level

def test_symbol_graph_shows_callers_and_callees_around_the_focus(db, real, repo):
    def go(svc):
        twice = sid(svc, "core/util.py", "twice")
        helper = sid(svc, "core/base.py", "helper")
        return (svc.get_graph("symbol", focus=twice, depth=1).data,
                svc.get_graph("symbol", focus=helper, depth=3, direction="in").data)
    around, callers = run(db, real, repo, go)
    labels = {n.qualified_name: n.distance for n in around.nodes}
    assert labels == {"twice": 0, "helper": 1, "Child.run": 1}
    edges = {(e.source, e.target) for e in around.edges}
    by_name = {n.qualified_name: n.id for n in around.nodes}
    assert (by_name["twice"], by_name["helper"]) in edges and (by_name["Child.run"], by_name["twice"]) in edges
    up = {n.label: n.distance for n in callers.nodes}
    assert up["helper"] == 0 and up["twice"] == 1 and up["run"] == 2
    assert all(not n.symbol_type.startswith(("JSX_", "HTML_", "CSS_")) for n in callers.nodes if n.kind == "symbol")


def test_module_level_calls_start_at_a_module_node(db, real, repo):
    g = run(db, real, repo, lambda svc: svc.get_graph("symbol", focus=sid(svc, "app/main.py", "start"), direction="in").data)
    nodes = {n.id: n for n in g.nodes}
    assert nodes["module:app/main.py"].kind == "module" and nodes["module:app/main.py"].path == "app/main.py"
    assert {n.qualified_name for n in g.nodes if n.kind == "symbol"} == {"start", "cli"}
    focus_id = [n.id for n in g.nodes if n.focus][0]
    assert ("module:app/main.py", focus_id) in pairs(g)


def test_symbol_graph_follows_inheritance(db, real, repo):
    g = run(db, real, repo, lambda svc: svc.get_graph("symbol", focus=sid(svc, "app/main.py", "Child"),
                                                      kinds="inherit", direction="out").data)
    assert {n.qualified_name: n.distance for n in g.nodes} == {"Child": 0, "Root": 1}
    assert [e.kinds for e in g.edges] == [{"inherit": 1}]


# ------------------------------------------------------------------------------------------------ isolation, validation, HTTP

def test_pr_layer_rows_never_appear_in_the_main_graph(db, real, repo):
    before = run(db, real, repo, lambda svc: svc.get_graph("file").data)
    with SessionLocal() as s:
        from database.models import Snapshot
        base = s.scalar(select(Snapshot).where(Snapshot.repo_id == repo.repo_id, Snapshot.kind == "MAIN"))
        pr = add_pr_snapshot(s, s.get(type(repo.repo), repo.repo_id), base)
        pf = add_file(s, pr, "pr_only.py")
        target = s.scalar(select(Symbol.symbol_id).where(Symbol.repo_id == repo.repo_id, Symbol.qualified_name == "helper"))
        s.add(FunctionCall(repo_id=repo.repo_id, source_file_id=pf.file_id, called_name="helper", resolution="EXACT",
                           target_symbol_id=target, evidence={"v": 1, "method": "x"}, resolution_method="x", line_number=1))
        s.commit()
    after = run(db, real, repo, lambda svc: svc.get_graph("file").data)
    assert after == before and "pr_only.py" not in {n.id for n in after.nodes}


@pytest.mark.parametrize("kwargs", [
    {"level": "galaxy"}, {"level": "file", "depth": 0}, {"level": "file", "depth": 4}, {"level": "file", "direction": "up"},
    {"level": "file", "kinds": "import,teleport"}, {"level": "symbol", "kinds": "import"}, {"level": "symbol"},
    {"level": "symbol", "focus": "not-a-uuid"}, {"level": "file", "max_nodes": 0}, {"level": "file", "focus": "../x.py"},
])
def test_invalid_parameters_are_refused(db, real, repo, kwargs):
    level = kwargs.pop("level")
    with pytest.raises(InvalidArgument):
        run(db, real, repo, lambda svc: svc.get_graph(level, **kwargs))


def test_unknown_focus_is_not_found(db, real, repo):
    for level, focus in (("file", "nope.py"), ("folder", "nope"), ("symbol", "00000000-0000-0000-0000-000000000000")):
        with pytest.raises(NotFound):
            run(db, real, repo, lambda svc: svc.get_graph(level, focus=focus))


def test_max_nodes_is_clamped(db, real, repo):
    g = run(db, real, repo, lambda svc: svc.get_graph("file", max_nodes=10_000).data)
    from app.retrieval import limits
    assert g.max_nodes == limits.GRAPH_MAX_NODES


def test_graph_route_is_authorized_like_every_retrieval_route(db, real, repo, client):
    ok = client.alice.get(url(repo, "graph?level=folder"))
    assert ok.status_code == 200 and [n["id"] for n in ok.json()["data"]["nodes"]][:3] == ["app", "core", "web"]
    assert ok.json()["snapshot"]["kind"] == "MAIN"
    assert client.alice.get(url(repo, "graph?level=file&depth=9")).status_code == 422
    assert client.bob.get(url(repo, "graph?level=folder")).status_code == 404
    assert client.anon.get(url(repo, "graph?level=folder")).status_code == 401
