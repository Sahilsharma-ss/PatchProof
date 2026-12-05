"""PROPOSED, not applied anywhere: permission hardening for Supabase's API roles.

Revision ID: 0008
Revises: 0007

This file is deliberately OUTSIDE migrations/versions/ so `alembic upgrade head` ignores it. To adopt it, move it to
migrations/versions/ (and renumber if another 0008 exists), review, apply to a scratch database first, then run
`python -m scripts.permission_audit` before and after. It has been exercised only on a local PostgreSQL that
imitates Supabase's roles and default privileges (docs/20_M1_Validation.md); it has NOT touched Supabase.

Why (found by the read-only audit of the live database, 2026-12-05):

  1. Six functions in `public` are EXECUTE-able by anon and authenticated even though migrations 0004, 0006 and 0007
     revoked those roles. `REVOKE ... FROM anon` removes only an explicit grant; PostgreSQL gives EXECUTE on every new
     function to PUBLIC, which anon and authenticated inherit. Today this exposes no data: all six are SECURITY
     INVOKER and the roles have no table privileges, so the calls fail with "permission denied". But the protection
     rests on one fact (table ACLs) and is invisible in the migrations.
  2. The default privileges of the migration role in `public` grant ALL on every NEW table, function and sequence to
     anon, authenticated and service_role. A table added by a later migration is therefore born readable and writable
     through the REST API unless that migration remembers to revoke and enable RLS (0006 and 0007 did; it is a habit,
     not a rule). New functions are also born executable by PUBLIC.
  3. `alembic_version` has row-level security off (no privileges are held by the API roles, so no exposure today).

What it does (idempotent; the API-role parts are skipped on a server that does not have those roles):

  * REVOKE ALL on every non-extension function in `public` from PUBLIC, anon and authenticated;
  * REVOKE ALL on every table, view and sequence in `public` from PUBLIC, anon and authenticated, and enable RLS on
    every table (including alembic_version);
  * change the migration role's default privileges: nothing is granted to anon/authenticated on new tables,
    functions or sequences in `public`, and new functions are no longer executable by PUBLIC.

The backend is unaffected: it connects as the owner (`postgres`), which keeps every privilege on its own objects,
and trigger functions are privilege-checked at CREATE TRIGGER time, not when they fire. service_role is untouched.
No policy is added: RLS stays deny-all for the API roles, as before.

Downgrade is a no-op on purpose: restoring the old, over-broad privileges would re-open the exposure.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0008"
down_revision: Union[str, Sequence[str], None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
            f   regprocedure;
            rel record;
            r   text;
            api text[] := ARRAY[]::text[];
        BEGIN
            FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    api := api || r;
                END IF;
            END LOOP;

            -- 1. Functions (extension-owned ones, e.g. pgcrypto, are not ours to change).
            FOR f IN
                SELECT p.oid::regprocedure FROM pg_proc p
                WHERE p.pronamespace = 'public'::regnamespace
                  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
            LOOP
                EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
                FOREACH r IN ARRAY api LOOP
                    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %I', f, r);
                END LOOP;
            END LOOP;

            -- 2. Tables, views, sequences; RLS on every table.
            FOR rel IN
                SELECT c.relname, c.relkind FROM pg_class c
                WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
            LOOP
                IF rel.relkind = 'S' THEN
                    EXECUTE format('REVOKE ALL ON SEQUENCE public.%I FROM PUBLIC', rel.relname);
                    FOREACH r IN ARRAY api LOOP
                        EXECUTE format('REVOKE ALL ON SEQUENCE public.%I FROM %I', rel.relname, r);
                    END LOOP;
                ELSE
                    EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC', rel.relname);
                    FOREACH r IN ARRAY api LOOP
                        EXECUTE format('REVOKE ALL ON TABLE public.%I FROM %I', rel.relname, r);
                    END LOOP;
                    IF rel.relkind IN ('r', 'p') THEN
                        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', rel.relname);
                    END IF;
                END IF;
            END LOOP;

            -- 3. Default privileges of the role running this migration, for objects created in `public` later.
            FOREACH r IN ARRAY api LOOP
                EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I', r);
                EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I', r);
                EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM %I', r);
            END LOOP;
            -- PostgreSQL's built-in default (EXECUTE for PUBLIC on new functions) is not schema-scoped: it can only
            -- be switched off globally for this role. Objects this role creates in other schemas are affected too.
            ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
        END $$;
        """
    )


def downgrade() -> None:
    """No-op by design: re-granting would re-open the exposure this migration closes."""
