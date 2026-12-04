"""SQL through the real pipeline: scan -> persist -> resolve -> stored rows; incremental == full after random edits to a migration history."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from app.resolution.sql.resolver import SqlResolver
from database.models import EntityReference, File, Symbol

from .refs_state import differential, step_incremental_refs
from .test_resolution_incremental import write_tree
from .test_schema_v2 import count, make_main

M = "db/migrations/"
BASE = {
    M + "V1__init.sql": ("CREATE TABLE orgs (id SERIAL PRIMARY KEY, name text);\nCREATE TABLE users (id int PRIMARY KEY, org_id int REFERENCES orgs(id), email text);\n"
                         "CREATE INDEX idx_users_org ON users (org_id);\nCREATE VIEW v AS SELECT u.email, o.name FROM users u JOIN orgs o ON o.id = u.org_id;\n"),
    M + "V2__rename.sql": "ALTER TABLE users RENAME COLUMN email TO mail;\nALTER TABLE users ADD COLUMN age int;\nSELECT mail FROM users;\n",
    M + "V3__fn.sql": ("CREATE FUNCTION touch() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN UPDATE users SET age = 1 WHERE id = NEW.id; RETURN NEW; END $$;\n"
                       "CREATE TRIGGER t AFTER INSERT ON users FOR EACH ROW EXECUTE FUNCTION touch();\nALTER TABLE users ENABLE ROW LEVEL SECURITY;\n"
                       "CREATE POLICY p ON users USING (id = 1 AND age > 0);\n"),
    "db/queries.sql": "SELECT mail, age FROM users WHERE org_id = 1;\nSELECT x FROM nosuch;\nSELECT name FROM orgs;\n",
}
VARIANTS = {
    M + "V1__init.sql": [BASE[M + "V1__init.sql"], "CREATE TABLE orgs (id int, label text);\nCREATE TABLE users (id int, org_id int, email text);\n",
                         "CREATE TABLE users (id int, email text);\n", None],
    M + "V2__rename.sql": [BASE[M + "V2__rename.sql"], "ALTER TABLE users DROP COLUMN email;\n", "ALTER TABLE orgs RENAME TO companies;\nSELECT id FROM companies;\n",
                           "BEGIN;\nALTER TABLE users ADD COLUMN age int;\nROLLBACK;\n", "ALTER TABLE users ADD COLUMN (;\n", None],
    M + "V3__fn.sql": [BASE[M + "V3__fn.sql"], "DROP TABLE users;\n", "CREATE TABLE users (id int, mail text, age int);\n", None],
    "db/queries.sql": [BASE["db/queries.sql"], "SELECT mail FROM users;\n", None],
}
EXTRAS = {
    M + "V2_5__between.sql": "ALTER TABLE users DROP COLUMN org_id;\n", M + "V10__late.sql": "DROP TABLE orgs CASCADE;\nSELECT 1 FROM orgs;\n",
    "db/schema.sql": "CREATE TABLE users (id int, mail text, age int, org_id int);\nCREATE TABLE only_here (z int);\n",
    "db/mysql/m.sql": "CREATE TABLE `users` (`id` INT);\nSELECT id FROM users;\n", M + "V4__down.down.sql": "DROP TABLE users;\n",
}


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


@pytest.mark.parametrize("seed", range(20))
def test_sql_incremental_equals_full_after_random_edits(db, make_repo, tmp_path, seed):
    differential(db, make_repo, tmp_path, BASE, edit, seed, steps=8)


def project(db, make_repo, tmp_path):
    root = tmp_path / "tree"
    write_tree(root, dict(BASE))
    repo = make_repo()
    snap = make_main(db, repo)
    step_incremental_refs(db, repo, snap, root)
    return repo, snap, root


def test_scan_stores_sql_entities_and_resolves_references(db, make_repo, tmp_path):
    repo, snap, _ = project(db, make_repo, tmp_path)
    assert count(db, EntityReference, repo_id=repo, resolution="PENDING") == 0
    types = {t for (t,) in db.execute(select(Symbol.symbol_type).where(Symbol.repo_id == repo, Symbol.symbol_type.like("SQL_%")).distinct())}
    assert {"SQL_TABLE", "SQL_COLUMN", "SQL_CONSTRAINT", "SQL_INDEX", "SQL_VIEW", "SQL_FUNCTION", "SQL_TRIGGER", "SQL_POLICY", "SQL_STATEMENT"} <= types
    assert db.scalar(select(File.language).where(File.repo_id == repo, File.file_path == "db/queries.sql")) == "sql"
    bad = db.scalar(select(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_name == "nosuch"))
    assert bad.resolution == "UNRESOLVED" and bad.reason_code == "object_not_found"
    good = db.scalar(select(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_name == "mail", EntityReference.line_number == 1,
                                                   EntityReference.ref_kind == "SQL_COLUMN_REF", EntityReference.file_id == db.scalar(
                                                       select(File.file_id).where(File.repo_id == repo, File.file_path == "db/queries.sql"))))
    assert good.resolution == "EXACT" and good.target_symbol_id is not None


def test_a_migration_inserted_between_two_others_re_resolves_the_later_ones(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    (root / (M + "V2_5__between.sql")).write_text("ALTER TABLE users DROP COLUMN age;\n")
    step_incremental_refs(db, repo, snap, root)
    r = db.scalar(select(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_name == "age", EntityReference.ref_kind == "SQL_COLUMN_REF",
                                                EntityReference.file_id == db.scalar(select(File.file_id).where(File.repo_id == repo, File.file_path == M + "V3__fn.sql"))))
    assert r.resolution == "UNRESOLVED" and r.reason_code == "column_dropped"


def test_an_unchanged_rescan_re_resolves_nothing(db, make_repo, tmp_path):
    repo, snap, root = project(db, make_repo, tmp_path)
    stats, out = step_incremental_refs(db, repo, snap, root)
    st = out.resolvers["sql"]
    assert (stats.changed, st.dirty_files, st.refs_write.changed) == ([], 0, 0)


def test_a_new_resolver_version_re_resolves_everything(db, make_repo, tmp_path, monkeypatch):
    repo, snap, root = project(db, make_repo, tmp_path)
    monkeypatch.setattr(SqlResolver, "version", SqlResolver.version + 1)
    _, out = step_incremental_refs(db, repo, snap, root)
    assert out.resolvers["sql"].refs_write.changed == count(db, EntityReference, repo_id=repo, ref_kind="SQL_TABLE_REF") + db.scalar(
        select(text("count(*)")).select_from(EntityReference).where(EntityReference.repo_id == repo, EntityReference.ref_kind != "SQL_TABLE_REF",
                                                                   EntityReference.ref_kind.like("SQL_%")))


def test_repository_isolation(db, make_repo, tmp_path):
    a, _, _ = project(db, make_repo, tmp_path / "a")
    b, _, _ = project(db, make_repo, tmp_path / "b")
    targets = set(db.scalars(select(EntityReference.target_symbol_id).where(EntityReference.repo_id == b, EntityReference.target_symbol_id.is_not(None))))
    own = set(db.scalars(select(Symbol.symbol_id).where(Symbol.repo_id == b)))
    assert targets and targets <= own
