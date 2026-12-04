"""Resolution of SQL references against the schema history (S1 and S2)."""
from app.resolution.sql.resolver import SqlResolver
from tests.support.world import World


def world(tmp_path, files):
    w = World(tmp_path, files)
    w.resolve(SqlResolver)
    return w


def one(w, path, kind, name, nth=0):
    return w.ref(path, kind, name, nth)


def qn(w, r):
    t = w.target(r)
    return None if t is None else (t[1], t[2].rsplit("/", 1)[-1].split("@")[0])


MIG = "db/migrations/"


def test_tables_columns_and_foreign_keys_resolve_exactly(tmp_path):
    w = world(tmp_path, {"s.sql": ("CREATE TABLE orgs (id int PRIMARY KEY, name text);\n"
                                   "CREATE TABLE users (id int PRIMARY KEY, org_id int REFERENCES orgs(id), email text, CONSTRAINT u UNIQUE (email));\n"
                                   "CREATE INDEX i ON users (org_id);\nCREATE VIEW v AS SELECT u.email, o.name FROM users u JOIN orgs o ON o.id = u.org_id;\n"
                                   "SELECT email FROM users WHERE id = 1;\n")})
    r = one(w, "s.sql", "SQL_FOREIGN_KEY", "orgs")
    assert r.status == "EXACT" and w.target(r)[2].startswith("/table@1")
    r = one(w, "s.sql", "SQL_FK_COLUMN", "id")
    assert r.status == "EXACT" and "/table@1:0/col-id@1:" in w.target(r)[2]
    assert one(w, "s.sql", "SQL_CONSTRAINT_COLUMN", "email").status == "EXACT"
    assert one(w, "s.sql", "SQL_CONSTRAINT_COLUMN", "org_id", 1).status == "EXACT"                    # CREATE INDEX column
    assert {one(w, "s.sql", "SQL_COLUMN_REF", n, k).status for n, k in (("email", 0), ("name", 0), ("id", 0))} == {"EXACT"}
    q = [res for ref, res in w.refs_of("s.sql", "SQL_COLUMN_REF") if ref.line == 5]
    assert q and all(res.status == "EXACT" for res in q)


def test_unknowns_are_not_invented(tmp_path):
    w = world(tmp_path, {"s.sql": "CREATE TABLE t (a int);\nSELECT a, b FROM t;\nSELECT x FROM missing;\nINSERT INTO t (a, zzz) VALUES (1, 2);"})
    assert one(w, "s.sql", "SQL_COLUMN_REF", "b").reason == "column_not_found"
    assert one(w, "s.sql", "SQL_TABLE_REF", "missing").reason == "object_not_found"
    assert one(w, "s.sql", "SQL_COLUMN_REF", "x").reason == "object_not_found"
    assert one(w, "s.sql", "SQL_COLUMN_REF", "zzz").reason == "column_not_found"
    assert one(w, "s.sql", "SQL_COLUMN_REF", "a", 0).status == "EXACT"


def test_migrations_are_replayed_in_order_and_references_see_the_state_at_their_statement(tmp_path):
    w = world(tmp_path, {
        MIG + "V1__init.sql": "CREATE TABLE orgs (id int);\nCREATE TABLE users (id int, org_id int, email text);\n",
        MIG + "V2__change.sql": ("ALTER TABLE users RENAME COLUMN email TO mail;\nALTER TABLE orgs RENAME TO companies;\nALTER TABLE users DROP COLUMN org_id;\n"
                                 "ALTER TABLE users ADD COLUMN age int;\n"),
        MIG + "V3__use.sql": ("SELECT mail, age FROM users;\nSELECT email FROM users;\nSELECT org_id FROM users;\nSELECT * FROM orgs;\nSELECT * FROM companies;\n"),
        MIG + "V10__later.sql": "SELECT age FROM users;\nALTER TABLE users DROP COLUMN age;\n",
        MIG + "V9__earlier.sql": "SELECT email FROM users;\n"})
    s = lambda name, line: next(res for ref, res in w.refs_of(MIG + "V3__use.sql") if ref.name == name and ref.line == line)
    assert s("mail", 1).status == "EXACT" and s("age", 1).status == "EXACT"
    assert s("email", 2).reason == "column_renamed" and s("org_id", 3).reason == "column_dropped"
    assert s("orgs", 4).reason == "object_renamed" and s("companies", 5).status == "EXACT"
    # numeric order: V9 runs before V10 although "V10" < "V9" as text
    nine = next(res for ref, res in w.refs_of(MIG + "V9__earlier.sql") if ref.name == "email")
    assert nine.reason == "column_renamed"                           # V2 already renamed it
    ten = next(res for ref, res in w.refs_of(MIG + "V10__later.sql") if ref.name == "age" and ref.line == 1)
    assert ten.status == "EXACT"                                     # dropped only after this statement


def test_a_rename_keeps_the_identity_of_the_object(tmp_path):
    w = world(tmp_path, {MIG + "V1__a.sql": "CREATE TABLE orgs (id int);", MIG + "V2__b.sql": "ALTER TABLE orgs RENAME TO companies;",
                         MIG + "V3__c.sql": "SELECT id FROM companies;"})
    r = one(w, MIG + "V3__c.sql", "SQL_TABLE_REF", "companies")
    assert w.target(r)[1] == MIG + "V1__a.sql" and w.target(r)[2].startswith("/table@1")


def test_rolled_back_transactions_and_down_migrations_have_no_effect(tmp_path):
    w = world(tmp_path, {
        MIG + "V1__a.sql": "CREATE TABLE t (a int);\nBEGIN;\nALTER TABLE t ADD COLUMN gone int;\nROLLBACK;\nBEGIN;\nALTER TABLE t ADD COLUMN kept int;\nCOMMIT;\nSELECT gone, kept FROM t;",
        MIG + "V2__b.up.sql": "ALTER TABLE t ADD COLUMN up_col int;",
        MIG + "V2__b.down.sql": "ALTER TABLE t DROP COLUMN a;",
        MIG + "V3__c.sql": "-- migrate:up\nSELECT up_col, a FROM t;\n-- migrate:down\nALTER TABLE t DROP COLUMN up_col;"})
    path = MIG + "V1__a.sql"
    assert one(w, path, "SQL_COLUMN_REF", "gone").reason == "column_not_found" and one(w, path, "SQL_COLUMN_REF", "kept").status == "EXACT"
    p3 = MIG + "V3__c.sql"
    assert one(w, p3, "SQL_COLUMN_REF", "up_col").status == "EXACT" and one(w, p3, "SQL_COLUMN_REF", "a").status == "EXACT"


def test_drop_then_recreate_and_if_not_exists(tmp_path):
    w = world(tmp_path, {"s.sql": ("CREATE TABLE t (a int);\nCREATE TABLE IF NOT EXISTS t (b int);\nSELECT a FROM t;\nSELECT b FROM t;\n"
                                   "DROP TABLE t;\nSELECT a FROM t;\nCREATE TABLE t (b int);\nSELECT b FROM t;\nSELECT a FROM t;")})
    cols = {(ref.line, ref.name): res for ref, res in w.refs_of("s.sql", "SQL_COLUMN_REF")}
    assert cols[(3, "a")].status == "EXACT" and cols[(4, "b")].reason == "column_not_found"       # IF NOT EXISTS changed nothing
    tabs = {ref.line: res for ref, res in w.refs_of("s.sql", "SQL_TABLE_REF") if ref.qualifier == "from"}
    assert tabs[6].reason == "object_dropped" and tabs[8].status == "EXACT"
    assert cols[(8, "b")].status == "EXACT" and cols[(9, "a")].reason == "column_not_found"


def test_schema_qualification_search_path_and_ambiguity(tmp_path):
    p = "db/postgres/s.sql"
    w = world(tmp_path, {p: ("CREATE SCHEMA a;\nCREATE SCHEMA b;\nCREATE TABLE a.users (id int);\nCREATE TABLE b.users (id int, extra int);\n"
                             "CREATE TABLE public.only_public (x int);\nSELECT * FROM a.users;\nSELECT * FROM b.users;\nSELECT * FROM users;\n"
                             "SELECT * FROM only_public;\nSET search_path TO b, public;\nSELECT * FROM users;\nSELECT extra FROM users;\n"
                             "SELECT * FROM nosuch.users;")})
    t = {ref.line: res for ref, res in w.refs_of(p, "SQL_TABLE_REF") if ref.qualifier == "from"}
    assert t[6].status == "EXACT" and t[7].status == "EXACT" and w.target(t[6])[2] != w.target(t[7])[2]
    assert t[8].status == "AMBIGUOUS" and t[8].reason == "multiple_schemas" and len(t[8].candidates) == 2      # neither is on the default path
    assert t[9].status == "EXACT"
    assert t[11].status == "EXACT" and w.target(t[11])[2] == w.target(t[7])[2]                                 # search_path put b first
    assert one(w, p, "SQL_COLUMN_REF", "extra").status == "EXACT"
    assert t[13].reason == "object_not_found"


def test_postgres_case_folding_and_quoted_identifiers(tmp_path):
    w = world(tmp_path, {"db/postgres/s.sql": 'CREATE TABLE "Mixed" (a int, "B" int);\nCREATE TABLE lower_t (c int);\nSELECT * FROM "Mixed";\nSELECT * FROM mixed;\n'
                                               'SELECT * FROM LOWER_T;\nSELECT "B", b FROM "Mixed";\nSELECT C FROM lower_t;'})
    p = "db/postgres/s.sql"
    t = {ref.line: res for ref, res in w.refs_of(p, "SQL_TABLE_REF") if ref.qualifier == "from"}
    assert t[3].status == "EXACT" and t[4].reason == "identifier_case_mismatch" and t[5].status == "EXACT"
    c = {(ref.line, ref.name): res for ref, res in w.refs_of(p, "SQL_COLUMN_REF")}
    assert c[(6, "B")].status == "EXACT" and c[(6, "b")].reason == "identifier_case_mismatch" and c[(7, "C")].status == "EXACT"


def test_mysql_names_fold_case(tmp_path):
    w = world(tmp_path, {"db/mysql/s.sql": "CREATE TABLE `Users` (`Id` INT, Name VARCHAR(5));\nSELECT id, NAME FROM users;\nSELECT ID FROM USERS;"})
    p = "db/mysql/s.sql"
    assert all(res.status == "EXACT" for _, res in w.refs_of(p, "SQL_COLUMN_REF"))
    assert all(res.status == "EXACT" for _, res in w.refs_of(p, "SQL_TABLE_REF"))


def test_dialects_do_not_mix_and_standard_is_neutral(tmp_path):
    w = world(tmp_path, {"db/postgres/a.sql": "CREATE TABLE pg_only (x int);", "db/mysql/b.sql": "SELECT x FROM pg_only;",
                         "common.sql": "CREATE TABLE shared (y int);", "db/mysql/c.sql": "SELECT y FROM shared;"})
    assert one(w, "db/mysql/b.sql", "SQL_TABLE_REF", "pg_only").reason == "object_not_found"
    assert one(w, "db/mysql/c.sql", "SQL_TABLE_REF", "shared").status in ("INFERRED", "EXACT")


def test_scripts_and_migrations_see_each_other_and_two_definitions_are_ambiguous(tmp_path):
    w = world(tmp_path, {MIG + "V1__a.sql": "CREATE TABLE users (id int);\nCREATE TABLE only_mig (m int);", "schema.sql": "CREATE TABLE users (id int, extra int);\nCREATE TABLE only_script (s int);",
                         "queries.sql": "SELECT m FROM only_mig;\nSELECT s FROM only_script;\nSELECT id FROM users;"})
    q = {(ref.line, ref.name): res for ref, res in w.refs_of("queries.sql", "SQL_TABLE_REF")}
    assert q[(1, "only_mig")].status == "EXACT" and q[(2, "only_script")].status == "INFERRED"
    assert "cross_file_ordering_assumed" in q[(2, "only_script")].evidence["caveats"]
    u = q[(3, "users")]
    assert u.status == "AMBIGUOUS" and u.reason == "multiple_providers" and len(u.candidates) == 2


def test_unqualified_columns_use_the_candidate_tables(tmp_path):
    w = world(tmp_path, {"s.sql": ("CREATE TABLE a (id int, only_a int);\nCREATE TABLE b (id int, only_b int);\nCREATE TABLE opaque AS SELECT 1;\n"
                                   "SELECT only_a, only_b FROM a JOIN b ON a.id = b.id;\nSELECT id FROM a JOIN b ON true;\nSELECT only_a FROM a, opaque;\n"
                                   "SELECT only_a FROM a JOIN (SELECT 1 AS z) d ON true;")})
    c = {(ref.line, ref.name): res for ref, res in w.refs_of("s.sql", "SQL_COLUMN_REF") if ref.line >= 4}
    assert c[(4, "only_a")].status == "EXACT" and c[(4, "only_b")].status == "EXACT"
    assert c[(5, "id")].status == "AMBIGUOUS" and c[(5, "id")].reason == "ambiguous_column"
    assert c[(6, "only_a")].reason == "candidates_incomplete"                      # `opaque` has unknown columns
    assert c[(7, "only_a")].status == "INFERRED" and "derived_source_in_scope" in c[(7, "only_a")].evidence["caveats"]


def test_like_ctas_and_inheritance_columns(tmp_path):
    w = world(tmp_path, {"db/postgres/s.sql": ("CREATE TABLE parent (id int, p int);\nCREATE TABLE copy (LIKE parent INCLUDING ALL);\nCREATE TABLE child (c int) INHERITS (parent);\n"
                                                "CREATE TABLE ctas AS SELECT 1 AS one;\nSELECT p FROM copy;\nSELECT p, c FROM child;\nSELECT one FROM ctas;\nSELECT p FROM copy WHERE nope = 1;")})
    c = {(ref.line, ref.name): res for ref, res in w.refs_of("db/postgres/s.sql", "SQL_COLUMN_REF") if ref.line >= 5}
    assert c[(5, "p")].status == "INFERRED" and "column_copied_from_another_table" in c[(5, "p")].evidence["caveats"]
    assert c[(6, "c")].status == "EXACT" and c[(6, "p")].status in ("INFERRED", "EXACT")
    assert c[(7, "one")].reason == "columns_unknown"
    assert c[(8, "nope")].reason == "column_not_found"


def test_functions_overloads_arity_and_externals(tmp_path):
    w = world(tmp_path, {"db/postgres/s.sql": ("CREATE FUNCTION f(a int) RETURNS int LANGUAGE sql AS $$ SELECT a $$;\nCREATE FUNCTION f(a int, b int DEFAULT 1) RETURNS int LANGUAGE sql AS $$ SELECT a $$;\n"
                                                "CREATE FUNCTION g() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$;\nCREATE FUNCTION h(a int) RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;\n"
                                                "CREATE TABLE t (a int);\nCREATE TRIGGER tr BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION g();\nCREATE TRIGGER tr2 BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION nope();\n"
                                                "SELECT h(a), h(a, a), unknown_fn(a), f(a) FROM t;")})
    p = "db/postgres/s.sql"
    assert one(w, p, "SQL_TRIGGER_FUNCTION", "g").status == "EXACT"
    assert one(w, p, "SQL_TRIGGER_FUNCTION", "nope").status == "EXTERNAL"
    fr = {(ref.name, ref.extra.get("args")): res for ref, res in w.refs_of(p, "SQL_FUNCTION_REF")}
    assert fr[("h", 1)].status == "EXACT" and fr[("h", 2)].reason == "arity_mismatch"
    assert fr[("unknown_fn", 1)].status == "EXTERNAL" and fr[("f", 1)].status == "AMBIGUOUS"          # f(int) and f(int, int DEFAULT 1) both accept one argument


def test_views_depend_on_tables_and_views(tmp_path):
    w = world(tmp_path, {"s.sql": ("CREATE TABLE t (a int, b int);\nCREATE VIEW v1 AS SELECT a FROM t;\nCREATE VIEW v2 AS SELECT a FROM v1;\nCREATE VIEW v3 AS SELECT b FROM v1;\n"
                                   "DROP VIEW v1;\nSELECT a FROM v2;")})
    refs = {(ref.line, ref.name): res for ref, res in w.refs_of("s.sql", "SQL_TABLE_REF")}
    assert w.target(refs[(2, "t")])[2].startswith("/table@1") and w.target(refs[(3, "v1")])[2].startswith("/view@2")
    assert refs[(5, "v1")].status == "EXACT"                                                     # the DROP names the view as it was
    cols = {(ref.line, ref.name): res for ref, res in w.refs_of("s.sql", "SQL_COLUMN_REF")}
    assert cols[(3, "a")].status in ("EXACT", "INFERRED") and cols[(4, "b")].reason in ("column_not_found", "columns_unknown")


def test_policies_triggers_rls_and_mysql_bodies(tmp_path):
    w = world(tmp_path, {"db/postgres/p.sql": ("CREATE TABLE users (id int, owner_id int);\nALTER TABLE users ENABLE ROW LEVEL SECURITY;\n"
                                               "CREATE POLICY p ON users USING (owner_id = 1 AND missing = 2);\nCREATE POLICY q ON nope USING (true);\nDROP POLICY p ON users;"),
                         "db/mysql/m.sql": ("CREATE TABLE users (id INT, y INT);\nDELIMITER //\nCREATE TRIGGER trg BEFORE INSERT ON users FOR EACH ROW SET NEW.y = 1//\n"
                                            "CREATE PROCEDURE p(IN a INT) BEGIN UPDATE users SET y = a WHERE id = a; UPDATE users SET ghost = 1; END//\nDELIMITER ;")})
    pp = "db/postgres/p.sql"
    assert one(w, pp, "SQL_TABLE_REF", "users", 1).status == "EXACT"                           # policy_table
    cols = {ref.name: res for ref, res in w.refs_of(pp, "SQL_COLUMN_REF")}
    assert cols["owner_id"].status == "EXACT" and cols["missing"].reason == "column_not_found"
    assert one(w, pp, "SQL_TABLE_REF", "nope").reason == "object_not_found"
    mp = "db/mysql/m.sql"
    mc = {(ref.name, ref.qualifier): res for ref, res in w.refs_of(mp, "SQL_COLUMN_REF")}
    assert mc[("y", "update_set")].status == "EXACT" and mc[("ghost", "update_set")].reason == "column_not_found"


def test_sequences_serial_and_types(tmp_path):
    w = world(tmp_path, {"db/postgres/s.sql": ("CREATE TYPE mood AS ENUM ('a');\nCREATE SEQUENCE explicit_seq;\nCREATE TABLE t (id SERIAL, m mood, z ghost_type, "
                                                "n int DEFAULT nextval('explicit_seq'), k int DEFAULT nextval('t_id_seq'), j int DEFAULT nextval('nope_seq'));")})
    p = "db/postgres/s.sql"
    assert one(w, p, "SQL_TYPE_REF", "mood").status == "EXACT" and one(w, p, "SQL_TYPE_REF", "ghost_type").reason == "object_not_found"
    assert one(w, p, "SQL_SEQUENCE_REF", "explicit_seq").status == "EXACT"
    k = one(w, p, "SQL_SEQUENCE_REF", "t_id_seq")
    assert k.status == "INFERRED" and "implicit_serial_sequence" in k.evidence["caveats"]
    assert one(w, p, "SQL_SEQUENCE_REF", "nope_seq").status == "UNRESOLVED"


def test_partial_files_cap_at_inferred(tmp_path):
    w = world(tmp_path, {"s.sql": "CREATE TABLE t (a int);\nCREATE TABLE (;\nSELECT a FROM t;"})
    assert w.statuses["s.sql"] == "PARTIAL"
    r = one(w, "s.sql", "SQL_TABLE_REF", "t")
    assert r.status == "EXACT" or "partial_file" in r.evidence.get("caveats", [])


def test_search_path_picks_the_schema_for_alter_and_drop_too(tmp_path):
    p = "db/postgres/s.sql"
    w = world(tmp_path, {p: ("CREATE SCHEMA a;\nCREATE SCHEMA b;\nCREATE TABLE a.users (id int);\nCREATE TABLE b.users (id int);\nSET search_path TO b, public;\n"
                             "ALTER TABLE users ADD COLUMN x int;\nSELECT x FROM b.users;\nSELECT x FROM a.users;\n")})
    c = {(ref.line, ref.name): res for ref, res in w.refs_of(p, "SQL_COLUMN_REF")}
    assert c[(7, "x")].status == "EXACT" and c[(8, "x")].reason == "column_not_found"


def test_search_path_in_the_resolver_prefers_the_first_schema_of_the_path(tmp_path):
    p = "db/postgres/s.sql"
    w = world(tmp_path, {p: ("CREATE SCHEMA a;\nCREATE SCHEMA b;\nCREATE TABLE a.t (x int);\nCREATE TABLE b.t (y int);\nSET search_path TO a, b;\nSELECT x FROM t;\nSET search_path TO b, a;\nSELECT y FROM t;")})
    c = {ref.name: res for ref, res in w.refs_of(p, "SQL_COLUMN_REF")}
    assert c["x"].status == "EXACT" and c["y"].status == "EXACT"
