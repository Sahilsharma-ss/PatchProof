"""Cross-language relationships through the real pipeline: stored, incrementally maintained, equal to a fresh full resolution after random edits."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from app.resolution.cross.resolver import CrossResolver
from database.models import EntityReference, File, Relationship, Symbol

from .refs_state import differential, step_incremental_refs
from .test_resolution_incremental import write_tree
from .test_schema_v2 import count, make_main

BASE = {
    "web/index.html": ('<link rel="stylesheet" href="css/site.css"><div id="app" class="card"><button id="go" onclick="start()">Go</button></div>'
                       '<script src="js/app.js"></script><script>function start() {}</script>'),
    "web/js/app.js": "document.getElementById('app');\ndocument.getElementById('gone');\ndocument.querySelector('.card');\nel.classList.add('on');\n",
    "web/css/site.css": ".card{a:b}\n.on{a:b}\n",
    "src/App.jsx": 'import styles from "./App.module.css";\nexport const A = () => <div id="root" className={styles.box}><p className="top">x</p></div>;\n',
    "src/App.module.css": ".box{a:b}\n",
    "db/migrations/V1__init.sql": "CREATE TABLE users (id int PRIMARY KEY, email text);\nCREATE TABLE orders (id int, total int);\n",
    "db/migrations/V2__ren.sql": "ALTER TABLE users RENAME COLUMN email TO mail;\n",
    "app/db.py": 'def f(cur):\n    cur.execute("SELECT mail FROM users WHERE id = %s")\n    cur.execute("SELECT email FROM users")\n',
    "app/models.py": 'class Order(Base):\n    __tablename__ = "orders"\n    id = Column(Integer)\n    total = Column(Integer)\n',
    "src/Dao.java": '@Entity @Table(name = "users")\nclass U { @Id Long id; @Column String mail; void f(java.sql.Connection c) throws Exception { c.prepareStatement("DELETE FROM orders WHERE id = ?"); } }\n',
}
VARIANTS = {
    "web/index.html": [BASE["web/index.html"], '<div id="other"></div><script src="js/app.js"></script>', '<link rel="stylesheet" href="css/site.css"><div class="card on"></div>', None],
    "web/js/app.js": [BASE["web/js/app.js"], "document.getElementById('other');\nel.classList.add('card');\n", "document.querySelectorAll('.card');\n", None],
    "web/css/site.css": [BASE["web/css/site.css"], ".card{a:b}\n", ".on{a:b}\n.on:hover{a:b}\n", None],
    "src/App.jsx": [BASE["src/App.jsx"], 'import styles from "./App.module.css";\nexport const A = () => <i className={styles.nope}/>;\n', None],
    "src/App.module.css": [BASE["src/App.module.css"], ".box{a:b}\n.box{c:d}\n", ".other{a:b}\n", None],
    "db/migrations/V1__init.sql": [BASE["db/migrations/V1__init.sql"], "CREATE TABLE users (id int PRIMARY KEY, mail text);\n", "CREATE TABLE orders (id int);\n", None],
    "db/migrations/V2__ren.sql": [BASE["db/migrations/V2__ren.sql"], "DROP TABLE orders;\n", None],
    "app/db.py": [BASE["app/db.py"], 'cur.execute("SELECT total FROM orders")\n', None],
    "app/models.py": [BASE["app/models.py"], 'class Order(Base):\n    __tablename__ = "ghost"\n', None],
    "src/Dao.java": [BASE["src/Dao.java"], "@Entity class U { @Id Long id; }\n", None],
}
EXTRAS = {
    "web/other.html": '<link rel="stylesheet" href="css/site.css"><div id="app"></div><script src="js/app.js"></script>',
    "web/css/more.css": ".on{a:b}\n.ghost{a:b}\n", "db/migrations/V3__x.sql": "ALTER TABLE orders ADD COLUMN extra int;\n", "db/schema.sql": "CREATE TABLE users (id int, mail text);\n",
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


@pytest.mark.parametrize("seed", range(24))
def test_cross_language_incremental_equals_full_after_random_edits(db, make_repo, tmp_path, seed):
    differential(db, make_repo, tmp_path, BASE, edit, seed, steps=8)


def project(db, make_repo, tmp_path):
    root = tmp_path / "tree"
    write_tree(root, dict(BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental_refs(db, repo, snap, root)
    return repo, snap, root


def row(db, repo, path, kind, name, nth=0):
    rows = db.scalars(select(EntityReference).join(File, File.file_id == EntityReference.file_id).where(
        EntityReference.repo_id == repo, File.file_path == path, EntityReference.ref_kind == kind, EntityReference.ref_name == name
    ).order_by(EntityReference.line_number)).all()
    return rows[nth]


def test_scan_stores_cross_language_references_and_resolves_them(db, make_repo, tmp_path):
    repo, snap, _ = project(db, make_repo, tmp_path)
    assert count(db, EntityReference, repo_id=repo, resolution="PENDING") == 0
    r = row(db, repo, "web/js/app.js", "JS_DOM_ID", "app")
    assert r.resolution == "EXACT" and r.target_symbol_id is not None
    assert row(db, repo, "web/js/app.js", "JS_DOM_ID", "gone").reason_code == "id_not_found"
    assert row(db, repo, "web/index.html", "HTML_EVENT_HANDLER", "start()").resolution == "EXACT"
    assert row(db, repo, "app/db.py", "EMBEDDED_SQL_COLUMN", "mail").resolution == "EXACT"
    assert row(db, repo, "app/db.py", "EMBEDDED_SQL_COLUMN", "email").reason_code == "column_renamed"
    assert row(db, repo, "app/models.py", "ORM_TABLE_MAPPING", "orders").resolution == "EXACT"
    assert row(db, repo, "src/Dao.java", "ORM_COLUMN_MAPPING", "mail").resolution == "INFERRED"       # the field name supplies the column name
    assert row(db, repo, "src/App.jsx", "JS_CSS_MODULE_CLASS", "box").resolution == "EXACT"
    types = {t for (t,) in db.execute(select(Relationship.relationship_type).where(Relationship.repo_id == repo).distinct())}
    assert {"STYLES", "STYLES_JSX"} <= types
    kinds = {t for (t,) in db.execute(select(Symbol.symbol_type).where(Symbol.repo_id == repo).distinct())}
    assert {"JSX_ELEMENT", "SQL_EMBEDDED_QUERY", "HTML_ELEMENT", "CSS_SELECTOR", "SQL_TABLE"} <= kinds


def test_renaming_a_column_re_resolves_the_embedded_queries(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "db/migrations/V2__ren.sql").write_text("ALTER TABLE users RENAME COLUMN mail TO mail2;\n")      # nonsense on purpose: `mail` is not a column at V2
    _, out = step_incremental_refs(db, repo, snap, root)
    assert row(db, repo, "app/db.py", "EMBEDDED_SQL_COLUMN", "mail").resolution == "UNRESOLVED"
    assert out.resolvers["cross"].dirty_files >= 1


def test_an_element_id_edit_re_resolves_the_script_that_looks_it_up(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "web/index.html").write_text(BASE["web/index.html"].replace('id="app"', 'id="renamed"'))
    step_incremental_refs(db, repo, snap, root)
    assert row(db, repo, "web/js/app.js", "JS_DOM_ID", "app").resolution == "UNRESOLVED"


def test_a_script_loaded_by_no_document_is_inferred_and_a_new_document_makes_it_exact(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / "web/orphan.js").write_text("document.getElementById('go');\n")
    step_incremental_refs(db, repo, snap, root)
    assert row(db, repo, "web/orphan.js", "JS_DOM_ID", "go").resolution == "INFERRED"
    (root / "web/page2.html").write_text('<button id="go"></button><script src="orphan.js"></script>')
    step_incremental_refs(db, repo, snap, root)
    r = row(db, repo, "web/orphan.js", "JS_DOM_ID", "go")
    assert r.resolution == "EXACT"                                           # page2.html loads it: only its element counts; index.html's `go` does not


def test_python_only_repositories_do_not_load_the_cross_resolver(db, make_repo, tmp_path):
    root = tmp_path / "tree"
    write_tree(root, {"a.py": "def f():\n    return 1\n", "b.py": "from a import f\nf()\n"})
    repo = make_repo()
    snap = make_main(db, repo)
    _, out = step_incremental_refs(db, repo, snap, root)
    assert "cross" not in out.resolvers and "web" not in out.resolvers and "sql" not in out.resolvers


def test_a_new_cross_resolver_version_re_resolves_everything(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    monkeypatch.setattr(CrossResolver, "version", CrossResolver.version + 1)
    _, out = step_incremental_refs(db, repo, snap, root)
    assert out.resolvers["cross"].refs_write.changed > 5


def test_repository_isolation(db, make_repo, tmp_path):
    a, _, _ = project(db, make_repo, tmp_path / "a")
    b, _, _ = project(db, make_repo, tmp_path / "b")
    targets = set(db.scalars(select(EntityReference.target_symbol_id).where(EntityReference.repo_id == b, EntityReference.target_symbol_id.is_not(None))))
    own = set(db.scalars(select(Symbol.symbol_id).where(Symbol.repo_id == b)))
    assert targets and targets <= own
    edge_targets = set(db.scalars(select(Relationship.target_symbol_id).where(Relationship.repo_id == b, Relationship.relationship_type.in_(["STYLES", "STYLES_JSX"]))))
    assert edge_targets and edge_targets <= own
