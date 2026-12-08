"""
READ-ONLY audit of database privileges for the Supabase-style API roles. Writes nothing.

    DATABASE_URL=postgresql+psycopg://... python -m scripts.permission_audit [--sslmode require|disable]

Every statement runs in a read-only transaction that is rolled back. Prints names and counts only, never
credentials or data. Exit code 1 if any check fails, so it can gate a migration review or CI.

Checks (for roles `anon` and `authenticated` and for PUBLIC, where those roles exist):
  F  no function in `public` (extension functions excluded) may be executable
  T  no table, view or sequence in `public` may carry any privilege
  R  row-level security enabled on every table in `public`
  V  views run with the caller's rights (security_invoker)
  D  the connecting role's default ACLs in `public` must grant nothing to them, and must not leave EXECUTE on
     new functions to PUBLIC (other roles' defaults, e.g. supabase_admin, are listed as INFO only)
"""
from __future__ import annotations

import argparse
import os
import sys

import sqlalchemy as sa

ROLES = ("anon", "authenticated")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sslmode", default=os.getenv("DB_SSLMODE", "require"))
    args = ap.parse_args()
    url = os.getenv("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    eng = sa.create_engine(url, connect_args={"sslmode": args.sslmode,
                                              "options": "-c default_transaction_read_only=on"})
    problems: list[str] = []
    with eng.connect() as c:
        c.execute(sa.text("set transaction read only"))
        present = [r for r in ROLES if c.execute(sa.text("select 1 from pg_roles where rolname=:r"), {"r": r}).scalar()]
        print("API roles present:", present or "none (plain PostgreSQL: only PUBLIC is checked)")
        grantees = ["public"] + present

        # F: functions
        for r in c.execute(sa.text("""
            select p.oid::regprocedure::text from pg_proc p where p.pronamespace='public'::regnamespace
            and not exists (select 1 from pg_depend d where d.objid=p.oid and d.deptype='e') order by 1""")):
            for g in grantees:
                if c.execute(sa.text("select has_function_privilege(:g, CAST(:f AS regprocedure), 'EXECUTE')"),
                             {"g": g, "f": r[0]}).scalar():
                    problems.append(f"F  {g} can EXECUTE {r[0]}")

        # T: relations
        for name, kind in c.execute(sa.text("""select relname, relkind from pg_class where relnamespace='public'::regnamespace
                                               and relkind in ('r','v','m','p','S') order by 1""")):
            for g in grantees:
                privs = ("USAGE", "SELECT", "UPDATE") if kind == "S" else \
                        ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                fn = "has_sequence_privilege" if kind == "S" else "has_table_privilege"
                held = [p for p in privs if c.execute(sa.text(f"select {fn}(:g, :t, :p)"),
                                                      {"g": g, "t": f"public.{name}", "p": p}).scalar()]
                if held:
                    problems.append(f"T  {g} holds {','.join(held)} on {name}")

        # R: RLS
        for (name,) in c.execute(sa.text("""select relname from pg_class where relnamespace='public'::regnamespace
                                            and relkind in ('r','p') and not relrowsecurity order by 1""")):
            problems.append(f"R  row-level security is off on {name}")

        # V: views
        for name, opts in c.execute(sa.text("""select relname, coalesce(reloptions::text,'') from pg_class
                                               where relnamespace='public'::regnamespace and relkind='v'""")):
            if "security_invoker=true" not in opts:
                problems.append(f"V  view {name} is not security_invoker")

        # D: default ACLs of the connecting role
        me = c.execute(sa.text("select current_user")).scalar()
        for ns, kind, acl in c.execute(sa.text("""select coalesce(defaclnamespace::regnamespace::text,'*'), defaclobjtype, defaclacl::text
                                                 from pg_default_acl where pg_get_userbyid(defaclrole)=current_user""")):
            if ns not in ("public", "*"):
                continue
            for g in present:
                if f"{g}=" in acl:
                    problems.append(f"D  default ACL of {me} in {ns} for object type {kind} grants to {g}: {acl}")
        # PostgreSQL's built-in default gives PUBLIC EXECUTE on new functions. It is switched off only by a GLOBAL
        # (not schema-scoped) default-ACL entry whose list has no PUBLIC grantee; PUBLIC appears as "=X/owner".
        has_public_exec_default = not c.execute(sa.text(
            r"""select 1 from pg_default_acl where pg_get_userbyid(defaclrole)=current_user and defaclobjtype='f'
               and defaclnamespace=0 and defaclacl::text !~ '(^\{|,)=X/'""")).scalar()
        if has_public_exec_default:
            problems.append(f"D  new functions created by {me} are EXECUTE-able by PUBLIC (no global default revoke)")
        # Default ACLs of OTHER roles (Supabase's own `supabase_admin`, which installs extensions into `public`) also grant
        # the API roles access to what those roles create. This role cannot change them, so they are reported, not failed.
        notes = [f"role {role} has default ACLs in {ns} (object type {kind}) that grant to {', '.join(g for g in present if f'{g}=' in acl)}"
                 for role, ns, kind, acl in c.execute(sa.text("""
                     select pg_get_userbyid(defaclrole), coalesce(defaclnamespace::regnamespace::text,'*'), defaclobjtype, defaclacl::text
                     from pg_default_acl where pg_get_userbyid(defaclrole) <> current_user"""))
                 if ns in ("public", "*") and any(f"{g}=" in acl for g in present)]
        c.rollback()

    print(f"{len(problems)} problem(s)")
    for p in problems:
        print("  ", p)
    for n in notes:
        print("   INFO (not a failure; outside this role's control):", n)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
