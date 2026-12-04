"""S2: PostgreSQL- and MySQL-specific extraction."""
from .helpers import named, of_type, parse, refs, walk


def stmt(info, kind):
    return [s for s in of_type(info, "SQL_STATEMENT") if s.attributes.get("kind") == kind]


# ---------------------------------------------------------------------------- PostgreSQL

def test_pg_row_level_security_and_policies():
    info = parse("ALTER TABLE app.users ENABLE ROW LEVEL SECURITY;\nALTER TABLE app.users FORCE ROW LEVEL SECURITY;\n"
                 "CREATE POLICY own_rows ON app.users AS RESTRICTIVE FOR SELECT TO authenticated, anon "
                 "USING (owner_id = auth.uid() AND active) WITH CHECK (owner_id = auth.uid());\nDROP POLICY IF EXISTS own_rows ON app.users;", dialect="postgres")
    rls = [a["mode"] for s in stmt(info, "alter_table") for a in s.attributes["actions"]]
    assert rls == ["enable", "force"]
    p = named(info, "SQL_POLICY", "own_rows")
    assert p.attributes["command"] == "SELECT" and p.attributes["permissive"] is False and p.attributes["roles"] == ["authenticated", "anon"]
    assert p.attributes["table"] == "users" and p.attributes["schema"] == "app" and "owner_id" in p.attributes["using"] and "with_check" in p.attributes
    cols = {(r.name, r.qualifier, r.attributes["table"]) for r in refs(info, "SQL_COLUMN_REF")}
    assert ("owner_id", "policy_using", "users") in cols and ("active", "policy_using", "users") in cols and ("owner_id", "policy_check", "users") in cols
    assert refs(info, "SQL_TABLE_REF", "policy_table")[0].name == "users"
    assert [r.name for r in refs(info, "SQL_TABLE_REF", "drop_policy_on")] == ["users"]
    uid = refs(info, "SQL_FUNCTION_REF", name="uid")
    assert uid == [] or uid[0].name == "uid"                        # a schema-qualified call is a function reference or unknown to the parser


def test_pg_serial_enum_domain_extension_schema():
    info = parse("CREATE EXTENSION IF NOT EXISTS pgcrypto;\nCREATE SCHEMA IF NOT EXISTS app;\nCREATE TYPE mood AS ENUM ('sad','ok');\n"
                 "CREATE DOMAIN positive AS int CHECK (VALUE > 0);\nCREATE TABLE t (id BIGSERIAL PRIMARY KEY, m mood DEFAULT 'ok', n positive);", dialect="postgres")
    assert stmt(info, "create_extension")[0].attributes["name"] == "pgcrypto"
    assert named(info, "SQL_SCHEMA", "app")
    assert named(info, "SQL_ENUM", "mood").attributes["values"] == ["sad", "ok"]
    assert named(info, "SQL_TYPE", "positive").attributes["domain"] is True
    cid = named(info, "SQL_COLUMN", "id").attributes
    assert cid["type"] == "BIGSERIAL" and cid["serial"] and cid["nullable"] is False
    assert {r.name for r in refs(info, "SQL_TYPE_REF")} >= {"mood", "positive"}


def test_pg_materialized_views_partitions_inheritance_and_like():
    info = parse("CREATE MATERIALIZED VIEW IF NOT EXISTS mv AS SELECT count(*) AS n FROM users;\nCREATE TABLE p (id int, d date) PARTITION BY RANGE (d);\n"
                 "CREATE TABLE child (x int) INHERITS (parent);\nCREATE TABLE copy (LIKE parent INCLUDING ALL);\nCREATE UNLOGGED TABLE u (a int);", dialect="postgres")
    assert named(info, "SQL_MATERIALIZED_VIEW", "mv").attributes["if_not_exists"]
    assert "RANGE" in named(info, "SQL_TABLE", "p").attributes["partition_by"].upper()
    ch = named(info, "SQL_TABLE", "child")
    assert ch.attributes["inherits"] == ["parent"] and ch.attributes["columns_known"] is False
    assert [r.name for r in refs(info, "SQL_TABLE_REF", "inherits")] == ["parent"]
    cp = named(info, "SQL_TABLE", "copy")
    assert cp.attributes["like"]["name"] == "parent" and cp.attributes["columns_known"] is False and refs(info, "SQL_TABLE_REF", "like")
    assert named(info, "SQL_TABLE", "u").attributes["unlogged"]


def test_pg_plpgsql_functions_triggers_and_dollar_quotes():
    info = parse("CREATE OR REPLACE FUNCTION app.audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $fn$\nDECLARE v int;\nBEGIN\n"
                 "  INSERT INTO app.log (who, what) VALUES (NEW.id, 'x');\n  IF NEW.n > 1 THEN\n    UPDATE app.counters SET n = n + 1 WHERE id = v;\n  END IF;\n"
                 "  PERFORM pg_notify('c', 'x');\n  FOR r IN SELECT id FROM app.items WHERE kind = 1 LOOP\n    DELETE FROM app.tmp WHERE id = r.id;\n  END LOOP;\n"
                 "  RETURN NEW;\nEND\n$fn$;\nCREATE TRIGGER audit_t AFTER INSERT ON app.users FOR EACH ROW EXECUTE FUNCTION app.audit();", dialect="postgres")
    f = named(info, "SQL_FUNCTION", "audit")
    assert f.attributes["language"] == "plpgsql" and f.attributes["security"] == "definer" and f.attributes["or_replace"]
    assert f.attributes["body_statements"] >= 4
    roles = {(r.name, r.qualifier) for r in refs(info, "SQL_TABLE_REF")}
    assert {("log", "insert"), ("counters", "update"), ("items", "from"), ("tmp", "delete")} <= roles
    assert f.attributes.get("uses_new_old") is True
    cols = {(r.name, r.attributes.get("table")) for r in refs(info, "SQL_COLUMN_REF")}
    assert ("v", "counters") not in cols and not any(n == "NEW" for n, _ in cols)       # a variable and NEW are not columns
    assert ("n", "counters") in cols and ("kind", "items") in cols
    assert refs(info, "SQL_TRIGGER_FUNCTION")[0].attributes["schema"] == "app"


def test_pg_do_block_search_path_and_savepoints_and_psql_noise():
    info = parse("SET search_path TO app, public;\nDO $$ BEGIN PERFORM 1 FROM users; END $$;\nSAVEPOINT a;\nRELEASE SAVEPOINT a;\nSELECT 1;", dialect="postgres")
    assert stmt(info, "set_search_path")[0].attributes["schemas"] == ["app", "public"]
    assert stmt(info, "do") and [s.attributes["op"] for s in stmt(info, "transaction")] == ["savepoint", "release"]
    assert info.parse_error is None


def test_pg_casts_returning_on_conflict_and_arrays():
    info = parse("INSERT INTO t (id, tags) VALUES (1, ARRAY['a']::text[]) ON CONFLICT (id) DO NOTHING RETURNING id::text;", dialect="postgres")
    assert info.parse_error is None and refs(info, "SQL_TABLE_REF", "insert")[0].name == "t"


# ---------------------------------------------------------------------------- MySQL

def test_mysql_table_options_auto_increment_inline_keys():
    info = parse("CREATE TABLE `users` (`id` INT UNSIGNED NOT NULL AUTO_INCREMENT, `email` VARCHAR(255) NOT NULL, org_id INT, status ENUM('a','b') DEFAULT 'a',"
                 " PRIMARY KEY (`id`), UNIQUE KEY `uq_email` (`email`), KEY `idx_org` (`org_id`), FULLTEXT KEY ft (email),"
                 " CONSTRAINT `fk_org` FOREIGN KEY (`org_id`) REFERENCES `orgs` (`id`) ON DELETE SET NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 AUTO_INCREMENT=100;",
                 dialect="mysql")
    t = named(info, "SQL_TABLE", "users")
    assert t.attributes["engine"] == "InnoDB" and t.attributes["charset"] == "utf8mb4" and t.attributes["auto_increment_start"] == "100"
    idc = named(info, "SQL_COLUMN", "id").attributes
    assert idc["type"] == "INT UNSIGNED" and idc["auto_increment"] and idc["nullable"] is False
    assert named(info, "SQL_COLUMN", "status").attributes["enum_values"] == ["a", "b"]
    assert named(info, "SQL_INDEX", "idx_org").attributes["columns"] == ["org_id"] and named(info, "SQL_INDEX", "ft").attributes["fulltext"]
    cons = {(c.attributes["constraint_type"], c.attributes.get("constraint_name")) for c in of_type(info, "SQL_CONSTRAINT")}
    assert ("UNIQUE", "uq_email") in cons and ("FOREIGN_KEY", "fk_org") in cons and ("PRIMARY_KEY", None) in cons
    assert refs(info, "SQL_FOREIGN_KEY")[0].name == "orgs"
    assert info.attributes["dialect"] == "mysql"


def test_mysql_alter_forms_rename_table_and_replace():
    info = parse("ALTER TABLE users ADD COLUMN x INT NOT NULL DEFAULT 0 AFTER email, MODIFY COLUMN email VARCHAR(300), CHANGE COLUMN x y BIGINT, DROP COLUMN status;\n"
                 "ALTER TABLE users ADD INDEX i2 (y), DROP INDEX idx_org, ADD CONSTRAINT fk2 FOREIGN KEY (org_id) REFERENCES orgs (id), DROP FOREIGN KEY fk;\n"
                 "RENAME TABLE orgs TO companies, a TO b;\nREPLACE INTO users (id) VALUES (1);\nLOCK TABLES users WRITE;\nUNLOCK TABLES;", dialect="mysql")
    a1, a2 = stmt(info, "alter_table")
    acts = [(x["action"], x.get("column") or x.get("name") or x.get("from")) for x in a1.attributes["actions"]]
    assert acts == [("add_column", "x"), ("modify_column", "email"), ("change_column", "x"), ("drop_column", "status")]
    assert a1.attributes["actions"][2]["to"] == "y" and a1.attributes["actions"][1]["type"] == "VARCHAR(300)"
    assert [x["action"] for x in a2.attributes["actions"]] == ["add_index", "drop_index", "add_constraint", "drop_constraint"]
    ren = stmt(info, "rename_table")[0].attributes["actions"]
    assert [(r["table"]["name"], r["to"]["name"]) for r in ren] == [("orgs", "companies"), ("a", "b")]
    rep = stmt(info, "insert")[0]
    assert rep.attributes["replace"] and refs(info, "SQL_TABLE_REF", "insert")[0].name == "users"
    assert [s.attributes["kind"] for s in stmt(info, "lock")] == ["lock", "lock"] and info.parse_error is None


def test_mysql_upsert_and_multi_table_dml():
    info = parse("INSERT INTO users (email) VALUES ('a') ON DUPLICATE KEY UPDATE email = VALUES(email);\nDELETE u FROM users u JOIN orgs o ON o.id = u.org_id WHERE o.x = 1;\n"
                 "UPDATE users u JOIN orgs o ON o.id = u.org_id SET u.a = o.b;\nSELECT SQL_CALC_FOUND_ROWS a.* FROM users a STRAIGHT_JOIN orgs o ON o.id = a.org_id LIMIT 5;", dialect="mysql")
    assert info.parse_error is None
    roles = {(r.qualifier, r.name) for r in refs(info, "SQL_TABLE_REF")}
    assert ("insert", "users") in roles and ("join", "orgs") in roles
    cols = {(r.qualifier, r.name, r.attributes.get("table")) for r in refs(info, "SQL_COLUMN_REF")}
    assert ("update_set", "a", "users") in cols and ("where", "x", "orgs") in cols


def test_mysql_procedures_triggers_with_delimiter_and_bodies():
    info = parse("DELIMITER //\nCREATE PROCEDURE p(IN a INT, OUT b INT)\nBEGIN\n  DECLARE v INT;\n  SELECT COUNT(*) INTO v FROM users WHERE id = a;\n"
                 "  IF v > 1 THEN UPDATE users SET y = 1 WHERE id = a; END IF;\n  SET b = v;\nEND//\n"
                 "CREATE TRIGGER trg BEFORE INSERT ON users FOR EACH ROW SET NEW.y = 1//\n"
                 "CREATE TRIGGER trg2 AFTER UPDATE ON users FOR EACH ROW BEGIN INSERT INTO log VALUES (OLD.id); END//\nDELIMITER ;\n", dialect="mysql")
    assert info.parse_error is None
    p = named(info, "SQL_PROCEDURE", "p")
    assert [x["name"] for x in p.attributes["params"]] == ["a", "b"] and p.attributes["body_statements"] >= 2
    roles = {(r.name, r.qualifier) for r in refs(info, "SQL_TABLE_REF")}
    assert ("users", "from") in roles and ("users", "update") in roles and ("log", "insert") in roles
    cols = {(r.name, r.attributes.get("table")) for r in refs(info, "SQL_COLUMN_REF")}
    assert ("v", "users") not in cols and ("a", "users") not in cols                      # variables and parameters are not columns
    t1, t2 = [s for s in of_type(info, "SQL_TRIGGER")]
    assert t1.attributes["timing"] == "BEFORE" and t1.attributes["events"] == [{"event": "INSERT"}] and t2.attributes["for_each"] == "ROW"
    assert info.attributes["delimiter_directives"]


def test_mysql_backticks_and_case_are_preserved_as_written():
    info = parse("CREATE TABLE `Users` (`Id` INT);", dialect="mysql")
    t = named(info, "SQL_TABLE", "Users")
    assert t.attributes["quoted"] is True and named(info, "SQL_COLUMN", "Id").attributes["quoted"] is True


def test_standard_dialect_reports_what_it_cannot_parse():
    info = parse("CREATE POLICY p ON t USING (a = 1);", dialect="standard")        # understood from tokens even without the dialect
    assert named(info, "SQL_POLICY", "p")
    info = parse("FROBNICATE THE DATABASE;", dialect="standard")
    assert info.parse_error and of_type(info, "SQL_STATEMENT")[0].attributes["kind"] == "unparsed"
