"""X3: SQL embedded in Python / JavaScript / TypeScript / Java and explicit ORM mappings, resolved against the repository's schema."""
from app.resolution.cross.resolver import CrossResolver
from app.services.parser.parser_manager import ParserManager
from tests.support.world import World

SCHEMA = {
    "db/migrations/V1__init.sql": ("CREATE TABLE users (id int PRIMARY KEY, email text NOT NULL, org_id int);\nCREATE TABLE orgs (id int PRIMARY KEY, name text);\n"
                                   "CREATE TABLE sessions (token text, user_id int, expires timestamp);\nCREATE TABLE blog_posts (id int, post_title text);\n"
                                   "CREATE TABLE accounts (acct_id int, owner text);\nCREATE TABLE user_profile (id int, bio text);\nCREATE TABLE people (id int, full_name text, email text);\n"),
    "db/migrations/V2__drop.sql": "ALTER TABLE users RENAME COLUMN email TO mail;\nDROP TABLE sessions;\n",
}


def run(tmp_path, files):
    w = World(tmp_path, {**SCHEMA, **files})
    w.resolve(CrossResolver)
    return w


def test_python_queries_bind_to_tables_and_columns(tmp_path):
    w = run(tmp_path, {"app/db.py": (
        'SQL = "SELECT u.id, o.name FROM users u JOIN orgs o ON o.id = u.org_id WHERE u.mail = %s"\n'
        'def load(cur, tbl):\n    cur.execute(SQL, (1,))\n    cur.execute("SELECT email FROM users")\n    cur.execute("SELECT * FROM sessions")\n'
        '    cur.execute(f"SELECT * FROM {tbl}")\n    cur.execute("SELECT nope FROM orgs")\n    print("delete from the list")\n')})
    p = "app/db.py"
    assert w.ref(p, "EMBEDDED_SQL_TABLE", "users").status == "EXACT" and w.ref(p, "EMBEDDED_SQL_TABLE", "orgs").status == "EXACT"
    assert w.ref(p, "EMBEDDED_SQL_COLUMN", "mail").status == "EXACT"                    # renamed in V2: the query uses the new name
    assert w.ref(p, "EMBEDDED_SQL_COLUMN", "email").reason == "column_renamed"
    assert w.ref(p, "EMBEDDED_SQL_TABLE", "sessions").reason == "object_dropped"
    assert w.ref(p, "EMBEDDED_SQL_COLUMN", "nope").reason == "column_not_found"
    dyn = [(r, res) for r, res in w.refs_of(p, "EMBEDDED_SQL_TABLE") if r.dynamic]
    assert dyn and all(res.status == "UNRESOLVED" and res.reason == "dynamic_sql" for _, res in dyn)
    assert not [1 for r, _ in w.refs_of(p) if "list" in r.name]                           # prose is not SQL


def test_query_positions_are_exact_when_the_text_has_no_escapes(tmp_path):
    w = run(tmp_path, {"app/q.py": 'cur.execute("SELECT mail FROM users WHERE id = 1")\n'})
    r = w.facts("app/q.py", "EMBEDDED_SQL_TABLE", "users")
    assert (r.line, w.infos["app/q.py"].references[0].column) == (1, 'cur.execute("SELECT mail FROM '.__len__())


def test_javascript_and_java_queries(tmp_path):
    w = run(tmp_path, {
        "api/users.ts": 'export async function f(db) { return db.query("SELECT id, mail FROM users WHERE id = $1", [1]); }\n',
        "src/Dao.java": ('class Dao { void f(java.sql.Connection c, org.springframework.jdbc.core.JdbcTemplate t, String n) throws Exception {\n'
                         '  c.prepareStatement("DELETE FROM sessions WHERE token = ?");\n  t.queryForObject("SELECT name FROM orgs WHERE id = ?", String.class, 1);\n'
                         '  c.prepareStatement("SELECT * FROM " + n);\n  em.createQuery("select u from User u");\n } }\n')})
    assert w.ref("api/users.ts", "EMBEDDED_SQL_TABLE", "users").status == "EXACT" and w.ref("api/users.ts", "EMBEDDED_SQL_COLUMN", "mail").status == "EXACT"
    assert w.ref("src/Dao.java", "EMBEDDED_SQL_TABLE", "sessions").reason == "object_dropped"
    assert w.ref("src/Dao.java", "EMBEDDED_SQL_TABLE", "orgs").status == "EXACT"
    assert any(r.dynamic for r, _ in w.refs_of("src/Dao.java", "EMBEDDED_SQL_TABLE"))
    assert not [1 for r, _ in w.refs_of("src/Dao.java") if r.name == "User"]               # JPQL names entities, not tables


def test_a_query_with_no_schema_in_the_repository_is_unresolved_not_invented(tmp_path):
    w = World(tmp_path, {"a.py": 'cur.execute("SELECT x FROM ghost")'})
    w.resolve(CrossResolver)
    r = w.ref("a.py", "EMBEDDED_SQL_TABLE", "ghost")
    assert r.status == "UNRESOLVED" and r.reason == "object_not_found"


def test_orm_mappings_python(tmp_path):
    w = run(tmp_path, {"app/models.py": (
        'class User(Base):\n    __tablename__ = "users"\n    id = Column(Integer, primary_key=True)\n    email = Column("mail", String)\n    ghost = Column(String)\n'
        'class Post(models.Model):\n    title = models.CharField(db_column="post_title")\n    class Meta:\n        db_table = "blog_posts"\n'
        'class Gone(Base):\n    __tablename__ = "no_such_table"\n')})
    p = "app/models.py"
    assert w.ref(p, "ORM_TABLE_MAPPING", "users").status == "EXACT" and w.ref(p, "ORM_TABLE_MAPPING", "blog_posts").status == "EXACT"
    assert w.ref(p, "ORM_TABLE_MAPPING", "no_such_table").reason == "object_not_found"
    c = w.ref(p, "ORM_COLUMN_MAPPING", "mail")                                        # explicit Column("mail") of the table users: renamed column
    assert c.status == "EXACT"
    assert w.ref(p, "ORM_COLUMN_MAPPING", "id").status == "INFERRED" and "name_taken_from_the_model" in w.ref(p, "ORM_COLUMN_MAPPING", "id").evidence["caveats"]
    assert w.ref(p, "ORM_COLUMN_MAPPING", "ghost").reason == "column_not_found"
    assert w.ref(p, "ORM_COLUMN_MAPPING", "post_title").status == "EXACT"


def test_orm_mappings_java_and_typescript(tmp_path):
    w = run(tmp_path, {
        "src/Account.java": ('@Entity @Table(name = "accounts")\nclass Account { @Id @Column(name = "acct_id") Long id; @Column String owner; @Column String missing; }\n'
                             '@Entity\nclass UserProfile { @Id Long id; }\n@Entity\nclass Nothing { @Id Long id; }\n'),
        "src/person.entity.ts": '@Entity("people")\nexport class Person { @Column({ name: "full_name" }) fullName: string; @Column() email: string; @Column() nope: string; }\n'})
    j = "src/Account.java"
    assert w.ref(j, "ORM_TABLE_MAPPING", "accounts").status == "EXACT"
    assert w.ref(j, "ORM_COLUMN_MAPPING", "acct_id").status == "EXACT" and w.ref(j, "ORM_COLUMN_MAPPING", "owner").status == "INFERRED"
    assert w.ref(j, "ORM_COLUMN_MAPPING", "missing").reason == "column_not_found"
    r = w.ref(j, "ORM_TABLE_MAPPING", "UserProfile")                                   # implicit: class name or snake_case
    assert r.status == "INFERRED" and "naming_strategy_assumed" in r.evidence["caveats"] and w.target(r)[0] == "symbol"
    assert w.ref(j, "ORM_TABLE_MAPPING", "Nothing").reason == "object_not_found"
    t = "src/person.entity.ts"
    assert w.ref(t, "ORM_TABLE_MAPPING", "people").status == "EXACT" and w.ref(t, "ORM_COLUMN_MAPPING", "full_name").status == "EXACT"
    assert w.ref(t, "ORM_COLUMN_MAPPING", "email").status == "INFERRED" and w.ref(t, "ORM_COLUMN_MAPPING", "nope").reason == "column_not_found"


def test_dialects_of_the_schema_are_respected(tmp_path):
    w = World(tmp_path, {"db/mysql/a.sql": "CREATE TABLE `only_mysql` (x INT);", "app/a.py": 'cur.execute("SELECT x FROM only_mysql WHERE y = ?")\ncur.execute("SELECT 1 FROM t RETURNING x::int")'})
    w.resolve(CrossResolver)
    r = w.ref("app/a.py", "EMBEDDED_SQL_TABLE", "only_mysql")
    assert r.status in ("EXACT", "INFERRED")                                            # standard-dialect query: compatible with the MySQL schema


def test_a_string_with_escapes_reports_one_position_for_all_its_references(tmp_path):
    w = run(tmp_path, {"app/q.py": 'cur.execute("SELECT mail,\\n id FROM users WHERE id = 1")\n'})
    cols = [r for r in w.infos["app/q.py"].references if r.kind.startswith("EMBEDDED")]
    assert {(r.start_line, r.column) for r in cols} == {(1, 12)}                           # the start of the literal
    sym = next(s for s in w.infos["app/q.py"].symbols if s.symbol_type == "SQL_EMBEDDED_QUERY")
    assert sym.attributes["position"] == "approximate"
