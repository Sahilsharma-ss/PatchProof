"""S1: the common SQL framework: dialect choice, statement splitting, entities, constraints, indexes, views, queries and scopes."""
import pytest

from app.services.parser.extractors.sql import dialects, migrations, splitter

from .helpers import named, of_type, parse, refs, walk


# ---------------------------------------------------------------------------- dialect choice and splitting

def test_dialect_comes_from_directive_option_path_then_content_and_says_which():
    assert parse("-- dialect: mysql\nSELECT 1;").attributes["dialect"] == "mysql"
    assert parse("SELECT 1;", dialect="postgresql").attributes["dialect_source"] == "option"
    i = parse("SELECT 1;", path="db/postgres/a.sql")
    assert (i.attributes["dialect"], i.attributes["dialect_source"]) == ("postgres", "path")
    i = parse("CREATE TABLE `t` (id INT AUTO_INCREMENT) ENGINE=InnoDB;")
    assert (i.attributes["dialect"], i.attributes["dialect_source"]) == ("mysql", "content") and "auto_increment" in i.attributes["dialect_features"]
    i = parse("CREATE TABLE t (id SERIAL); SELECT a::int FROM t RETURNING x;")
    assert i.attributes["dialect"] == "postgres"
    i = parse("SELECT 1;")
    assert (i.attributes["dialect"], i.attributes["dialect_source"]) == ("standard", "default")


def test_keywords_inside_strings_and_comments_do_not_choose_a_dialect():
    i = parse("-- AUTO_INCREMENT ENGINE UNSIGNED\nSELECT 'AUTO_INCREMENT ENGINE', 1;")
    assert i.attributes["dialect"] == "standard"


def test_statements_split_outside_strings_comments_and_dollar_quotes():
    src = "SELECT 'a;b'; -- c;\nSELECT 2; /* ; */ SELECT 3;\nCREATE FUNCTION f() RETURNS int LANGUAGE sql AS $$ SELECT 1; SELECT 2; $$;\nSELECT 5"
    st, _ = splitter.split_with_delimiters(src, "postgres")
    assert [s.text.split()[0] for s in st] == ["SELECT", "SELECT", "SELECT", "CREATE", "SELECT"]
    assert len(st) == 5 and st[3].text.count("SELECT") == 2


def test_mysql_delimiter_scripts_and_bodies_with_semicolons():
    src = ("DELIMITER //\nCREATE PROCEDURE p(IN a INT)\nBEGIN\n  IF a > 1 THEN SELECT 1; END IF;\n  SELECT * FROM t;\nEND//\nDELIMITER ;\nSELECT 2;\n"
           "CREATE TRIGGER t1 AFTER INSERT ON a FOR EACH ROW BEGIN INSERT INTO log VALUES (1); END;\nSELECT 3;")
    st, d = splitter.split_with_delimiters(src, "mysql")
    kinds = [s.text.split()[0] for s in st]
    assert kinds == ["CREATE", "SELECT", "CREATE", "SELECT"] and [x["delimiter"] for x in d] == ["//", ";"]


def test_statement_locations_are_exact():
    info = parse("\n\nCREATE TABLE a (\n  x int\n);\n\nCREATE TABLE b (y int);")
    ta, tb = of_type(info, "SQL_TABLE")
    assert (ta.start_line, ta.end_line, tb.start_line, tb.end_line) == (3, 5, 7, 7)
    assert named(info, "SQL_COLUMN", "x").start_line == 4


def test_unparseable_statements_are_kept_and_the_file_is_partial():
    info = parse("CREATE TABLE a (x int);\nCREATE TABLE (;\nSELECT 1;")
    assert info.parse_error and "line(s) 2" in info.parse_error and info.attributes["unparsed_count"] == 1
    bad = [s for s in of_type(info, "SQL_STATEMENT") if s.attributes["kind"] == "unparsed"]
    assert len(bad) == 1 and bad[0].start_line == 2 and bad[0].attributes["reason"]
    assert named(info, "SQL_TABLE", "a")


def test_empty_and_comment_only_files():
    assert parse("").symbols == [] and parse("-- nothing\n/* here */").symbols == []


# ---------------------------------------------------------------------------- DDL entities

def test_tables_columns_types_defaults_nullability():
    info = parse("CREATE TABLE app.t (a int NOT NULL, b varchar(20) DEFAULT 'x', c numeric(10,2) NULL, d text[], e timestamptz DEFAULT now(),"
                 " f int GENERATED ALWAYS AS IDENTITY, g int GENERATED ALWAYS AS (a*2) STORED);", dialect="postgres")
    t = named(info, "SQL_TABLE", "t")
    assert t.attributes["schema"] == "app" and t.attributes["column_names"] == list("abcdefg")
    col = {c.name: c.attributes for c in t.children if c.symbol_type == "SQL_COLUMN"}
    assert col["a"]["nullable"] is False and "nullable" not in col["b"] and col["c"]["nullable"] is True
    assert col["b"]["type"] == "VARCHAR(20)" and col["b"]["default"] == "'x'" and col["c"]["type"] == "DECIMAL(10, 2)"
    assert col["e"]["default"].lower().startswith("current_timestamp") or "now" in col["e"]["default"].lower()
    assert col["f"]["identity"] == "always" and col["g"]["stored"] is True and col["a"]["position"] == 1 and col["g"]["position"] == 7


def test_constraints_inline_and_table_level():
    info = parse("CREATE TABLE t (id int PRIMARY KEY, email text UNIQUE, org int REFERENCES orgs(id) ON DELETE CASCADE ON UPDATE SET NULL, "
                 "age int CHECK (age > 0), a int, b int, CONSTRAINT pk2 UNIQUE (a, b), CONSTRAINT fk2 FOREIGN KEY (a, b) REFERENCES o2 (x, y), "
                 "CONSTRAINT ck CHECK (a < b));", dialect="postgres")
    cons = [(c.attributes["constraint_type"], c.attributes.get("constraint_name"), c.attributes.get("columns")) for c in of_type(info, "SQL_CONSTRAINT")]
    assert ("PRIMARY_KEY", None, ["id"]) in cons and ("UNIQUE", None, ["email"]) in cons and ("UNIQUE", "pk2", ["a", "b"]) in cons
    assert ("CHECK", "ck", ["a", "b"]) in cons and ("CHECK", None, ["age"]) in cons
    fk = next(c for c in of_type(info, "SQL_CONSTRAINT") if c.attributes["constraint_type"] == "FOREIGN_KEY" and c.attributes["columns"] == ["org"])
    assert fk.attributes["ref_table"] == "orgs" and fk.attributes["on_delete"] == "CASCADE" and fk.attributes["on_update"] == "SET NULL"
    assert refs(info, "SQL_FOREIGN_KEY", name="orgs") and refs(info, "SQL_FK_COLUMN", name="id")
    fk2 = refs(info, "SQL_FOREIGN_KEY", name="o2")[0]
    assert fk2.attributes["columns"] == ["x", "y"] and fk2.attributes["local_columns"] == ["a", "b"]
    assert [r.name for r in refs(info, "SQL_FK_COLUMN") if r.attributes["table"] == "o2"] == ["x", "y"]


def test_constraint_column_references_point_at_the_column_text():
    info = parse("CREATE TABLE t (\n  id int,\n  CONSTRAINT pk PRIMARY KEY (id)\n);")
    r = refs(info, "SQL_CONSTRAINT_COLUMN", name="id")[0]
    assert (r.start_line, r.column) == (3, len("  CONSTRAINT pk PRIMARY KEY ("))


def test_indexes_including_expression_and_partial():
    info = parse("CREATE UNIQUE INDEX CONCURRENTLY idx ON app.users USING btree (lower(email), org_id DESC) INCLUDE (x) WHERE active;", dialect="postgres")
    ix = named(info, "SQL_INDEX", "idx")
    a = ix.attributes
    assert a["unique"] and a["method"] == "btree" and a["table"] == "users" and a["schema"] == "app" and a["columns"] == ["org_id"]
    assert a["expressions"] == ["LOWER(email)"] and a["include"] == ["x"] and "active" in a["where"] and a["concurrently"]
    assert {r.name for r in refs(info, "SQL_COLUMN_REF")} == {"email", "active"}
    assert refs(info, "SQL_TABLE_REF", "index")[0].name == "users" and refs(info, "SQL_CONSTRAINT_COLUMN", name="org_id")


def test_views_and_their_dependencies():
    info = parse("CREATE VIEW v AS SELECT u.id, o.name AS org FROM users u JOIN orgs o ON o.id = u.org_id WHERE u.active;\n"
                 "CREATE VIEW w (a, b) AS SELECT x, y FROM t;\nCREATE MATERIALIZED VIEW m AS SELECT count(*) FROM users;", dialect="postgres")
    v = named(info, "SQL_VIEW", "v")
    assert v.attributes["depends_on"] == ["orgs", "users"] and v.attributes["output_columns"] == ["id", "org"]
    assert named(info, "SQL_VIEW", "w").attributes["columns"] == ["a", "b"]
    assert named(info, "SQL_MATERIALIZED_VIEW", "m").attributes["materialized"]


def test_sequences_enums_and_types():
    info = parse("CREATE SEQUENCE app.seq START 5 INCREMENT BY 2 OWNED BY app.users.id;\nCREATE TYPE mood AS ENUM ('a','b');", dialect="postgres")
    s = named(info, "SQL_SEQUENCE", "seq")
    assert s.attributes["start"] == "5" and s.attributes["increment"] == "2"
    o = refs(info, "SQL_COLUMN_REF", "owned_by")[0]
    assert (o.name, o.attributes["table"], o.attributes["schema"]) == ("id", "users", "app")
    assert named(info, "SQL_ENUM", "mood").attributes["values"] == ["a", "b"]


def test_functions_procedures_triggers_headers():
    info = parse("CREATE FUNCTION f(a int, b text DEFAULT 'x') RETURNS int LANGUAGE sql STABLE SECURITY DEFINER AS $$ SELECT a + 1 $$;\n"
                 "CREATE TRIGGER t1 AFTER INSERT OR UPDATE OF a, b ON users FOR EACH ROW WHEN (NEW.a > 1) EXECUTE FUNCTION app.g();", dialect="postgres")
    f = named(info, "SQL_FUNCTION", "f")
    assert [p["name"] for p in f.attributes["params"]] == ["a", "b"] and f.attributes["returns"] == "INT" and f.attributes["language"] == "sql"
    assert f.attributes["volatility"] == "stable" and f.attributes["security"] == "definer"
    t = named(info, "SQL_TRIGGER", "t1")
    assert t.attributes["timing"] == "AFTER" and t.attributes["for_each"] == "ROW" and [e["event"] for e in t.attributes["events"]] == ["INSERT", "UPDATE"]
    assert t.attributes["events"][1]["columns"] == ["a", "b"]
    tf = refs(info, "SQL_TRIGGER_FUNCTION")[0]
    assert (tf.name, tf.attributes["schema"]) == ("g", "app") and refs(info, "SQL_TABLE_REF", "trigger_table")[0].name == "users"


def test_alter_drop_rename_actions_are_recorded_as_data():
    info = parse("ALTER TABLE t ADD COLUMN x int NOT NULL DEFAULT 0, DROP COLUMN y, RENAME COLUMN a TO b, ALTER COLUMN c TYPE bigint, "
                 "ADD CONSTRAINT u UNIQUE (x), DROP CONSTRAINT old;\nALTER TABLE t RENAME TO t2;\nDROP TABLE IF EXISTS a, b CASCADE;\nDROP INDEX idx;", dialect="postgres")
    a1, a2 = [s for s in of_type(info, "SQL_STATEMENT") if s.attributes["kind"] == "alter_table"]
    acts = [(x["action"], x.get("column") or x.get("name") or x.get("from")) for x in a1.attributes["actions"]]
    assert acts == [("add_column", "x"), ("drop_column", "y"), ("rename_column", "a"), ("alter_column", "c"), ("add_constraint", "u"),
                    ("drop_constraint", "old")]
    assert a1.attributes["actions"][3]["type"] == "BIGINT" and a2.attributes["actions"][0] == {"action": "rename_table", "to": {"name": "t2"}}
    assert named(info, "SQL_COLUMN", "x").attributes["via"] == "alter"
    drop = next(s for s in of_type(info, "SQL_STATEMENT") if s.attributes["kind"] == "drop" and s.attributes["object"] == "table")
    assert [n["name"] for n in drop.attributes["names"]] == ["a", "b"] and drop.attributes["cascade"] and drop.attributes["if_exists"]
    assert len(refs(info, "SQL_TABLE_REF", "drop")) == 3


# ---------------------------------------------------------------------------- queries: scopes, aliases, subqueries, CTEs

def cols(info):
    return [(r.name, r.qualifier, r.attributes.get("table"), r.attributes.get("bound")) for r in refs(info, "SQL_COLUMN_REF")]


def test_aliases_bind_columns_to_their_tables():
    info = parse("SELECT u.id, o.name FROM users u JOIN orgs o ON o.id = u.org_id WHERE u.active ORDER BY o.name;")
    got = {(n, t) for n, _, t, _ in cols(info)}
    assert got == {("id", "users"), ("id", "orgs"), ("name", "orgs"), ("org_id", "users"), ("active", "users")}
    assert {r.attributes["alias"] for r in refs(info, "SQL_TABLE_REF")} == {"u", "o"}
    st = of_type(info, "SQL_STATEMENT")[0]
    assert st.attributes["aliases"] == {"u": "users", "o": "orgs"} and st.attributes["join_count"] == 1


def test_unqualified_columns_bind_only_when_the_syntax_decides():
    info = parse("SELECT id FROM users;\nSELECT id FROM users u JOIN orgs o ON true;")
    a, b = [c for c in cols(info) if c[0] == "id"]
    assert a[3] == "sole_table" and a[2] == "users"
    bound = [r for r in refs(info, "SQL_COLUMN_REF") if r.attributes.get("candidates")]
    assert len(bound) == 1 and {c["name"] for c in bound[0].attributes["candidates"]} == {"users", "orgs"}


def test_ctes_and_derived_tables_shadow_and_are_not_table_columns():
    info = parse("WITH users AS (SELECT id FROM people) SELECT users.id, x.n FROM users JOIN (SELECT 1 AS n) x ON true;")
    assert [r.name for r in refs(info, "SQL_TABLE_REF")] == ["people"]            # `users` is the CTE, not the table
    assert {c[0] for c in cols(info)} == {"id"} and cols(info)[0][2] == "people"   # only the CTE body's own column


def test_subqueries_see_the_outer_scope_and_select_aliases_are_not_columns():
    info = parse("SELECT a.id, (SELECT count(*) FROM b WHERE b.a_id = a.id) AS n FROM a WHERE a.id IN (SELECT id FROM d) ORDER BY n;")
    got = {(t, n) for n, _, t, _ in cols(info)}
    assert ("a", "id") in got and ("b", "a_id") in got and ("d", "id") in got and not any(n == "n" for _, n in got)
    assert named(info, "SQL_STATEMENT", "SELECT a").attributes["subqueries"] == 2


def test_dml_statements_bind_set_where_and_returning():
    info = parse("INSERT INTO users (id, email) VALUES (1, 'a') ON CONFLICT (id) DO UPDATE SET email = excluded.email RETURNING id;\n"
                 "UPDATE users u SET email = o.name FROM orgs o WHERE o.id = u.org_id;\nDELETE FROM users USING orgs WHERE users.org_id = orgs.id;\n"
                 "INSERT INTO t2 (a) SELECT x FROM t1 WHERE y > 1;", dialect="postgres")
    roles = {(r.qualifier, r.name, r.attributes.get("table")) for r in refs(info, "SQL_COLUMN_REF")}
    assert ("insert_column", "id", "users") in roles and ("conflict_target", "id", "users") in roles and ("update_set", "email", "users") in roles
    assert ("update_set", "email", "users") in roles and ("where", "id", "orgs") in roles and ("insert_column", "a", "t2") in roles
    assert {"x", "y"} <= {n for _, n, _ in roles}
    kinds = [s.attributes["kind"] for s in of_type(info, "SQL_STATEMENT")]
    assert kinds == ["insert", "update", "delete", "insert"]


def test_function_calls_that_may_be_user_defined_are_references():
    info = parse("SELECT my_func(a), count(*), lower(b) FROM t;")
    assert [r.name for r in refs(info, "SQL_FUNCTION_REF")] == ["my_func"]


def test_dynamic_sql_in_a_body_is_counted_not_parsed():
    info = parse("CREATE FUNCTION f() RETURNS void LANGUAGE plpgsql AS $$ BEGIN EXECUTE 'DROP TABLE ' || quote_ident('x'); "
                 "DELETE FROM audit WHERE id = 1; END $$;", dialect="postgres")
    f = named(info, "SQL_FUNCTION", "f")
    assert f.attributes["dynamic_sql"] == 1 and refs(info, "SQL_TABLE_REF", "delete")[0].name == "audit"


def test_large_insert_is_parsed_up_to_its_first_row(monkeypatch):
    import app.services.parser.extractors.sql.extractor as ex
    monkeypatch.setattr(ex, "MAX_INSERT_CHARS", 100)
    rows = ",".join(f"({i}, 'name{i}')" for i in range(50))
    info = parse(f"INSERT INTO big (id, name) VALUES {rows};")
    st = of_type(info, "SQL_STATEMENT")[0]
    assert st.attributes["rows_truncated"] and refs(info, "SQL_TABLE_REF")[0].name == "big"


def test_transactions_group_statements_and_rolled_back_ones_are_marked():
    info = parse("BEGIN;\nCREATE TABLE a (x int);\nROLLBACK;\nBEGIN;\nCREATE TABLE b (x int);\nCOMMIT;\nCREATE TABLE c (x int);\nBEGIN;\nCREATE TABLE d (x int);")
    out = {s.name: (s.attributes.get("tx_id"), s.attributes.get("tx_outcome")) for s in info.symbols if s.symbol_type == "SQL_TABLE"}
    assert out == {"a": (1, "rolled_back"), "b": (2, "committed"), "c": (None, None), "d": (3, "unterminated")}


# ---------------------------------------------------------------------------- migration conventions

@pytest.mark.parametrize("path,tool,key,direction", [
    ("db/migrations/V12__add_users.sql", "flyway", [0, 12], "up"), ("db/migration/V1_2__x.sql", "flyway", [0, 1, 2], "up"),
    ("db/migrations/R__views.sql", "flyway", [1, 0], "up"), ("m/000003_add.up.sql", "golang-migrate", [0, 3], "up"),
    ("m/000003_add.down.sql", "golang-migrate", [0, 3], "down"), ("prisma/migrations/20240101120000_init/migration.sql", "prisma", [0, 20240101120000], "up"),
    ("db/migrate/20240101_add.sql", "numbered", [0, 20240101], "both"), ("migrations/zzz.sql", "directory", [2, 0], "both"),
])
def test_migration_path_conventions(path, tool, key, direction):
    m = migrations.classify(path)
    assert (m["tool"], m["order_key"], m["direction"]) == (tool, key, direction)


def test_non_migration_paths_and_markers():
    assert migrations.classify("sql/schema.sql") is None and migrations.classify("queries/users.sql") is None
    info = parse("-- migrate:up\nCREATE TABLE a (x int);\n-- migrate:down\nDROP TABLE a;", path="db/x.sql")
    assert info.attributes["migration"]["tool"] == "marker"
    down = [s for s in info.symbols if s.attributes.get("migration_section") == "down"]
    assert len(down) == 1 and down[0].attributes["kind"] == "drop"


def test_a_delete_without_using_binds_its_unqualified_columns_to_the_table():
    info = parse("DELETE FROM sessions WHERE expires < now() AND user_id = 3;")
    got = {(r.name, r.attributes.get("table"), r.attributes.get("bound")) for r in refs(info, "SQL_COLUMN_REF")}
    assert got == {("expires", "sessions", "sole_table"), ("user_id", "sessions", "sole_table")}
