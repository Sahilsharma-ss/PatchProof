"""Lock down the tables for Supabase's auto-generated REST API.

Revision ID: 0004
Revises: 0003

Supabase exposes every table in `public` through PostgREST. Without row-level
security (RLS) anyone holding the public anon key could read or write them.
This migration:

  * enables RLS on every table (no policies => anon/authenticated see nothing);
  * makes the views run with the caller's rights, so they cannot bypass RLS;
  * revokes anon/authenticated privileges on tables, views and functions.

The backend connects as the `postgres` role, which bypasses RLS, so the
application is unaffected. On a server without those Supabase roles (plain
PostgreSQL, CI) the REVOKE parts are skipped and RLS is still enabled.
Tables owned by the connecting role also bypass RLS, which is why the
integration tests keep working.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = (
    "users", "sessions", "repositories", "user_repositories", "snapshots",
    "scans", "files", "symbols", "parameters", "variables", "imports",
    "function_calls", "relationships", "unresolved_references",
    "symbol_embeddings",
)
VIEWS = ("symbol_edges", "file_dependencies")


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE t text; v text; r text;
        BEGIN
            FOREACH t IN ARRAY %(tables)s LOOP
                IF to_regclass('public.' || t) IS NOT NULL THEN
                    EXECUTE format('ALTER TABLE public.%%I ENABLE ROW LEVEL SECURITY', t);
                END IF;
            END LOOP;

            FOREACH v IN ARRAY %(views)s LOOP
                IF to_regclass('public.' || v) IS NOT NULL THEN
                    EXECUTE format('ALTER VIEW public.%%I SET (security_invoker = true)', v);
                END IF;
            END LOOP;

            FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %%I', r);
                    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM %%I', r);
                END IF;
            END LOOP;
        END $$;
        """ % {"tables": _arr(TABLES), "views": _arr(VIEWS)}
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE t text;
        BEGIN
            FOREACH t IN ARRAY %(tables)s LOOP
                IF to_regclass('public.' || t) IS NOT NULL THEN
                    EXECUTE format('ALTER TABLE public.%%I DISABLE ROW LEVEL SECURITY', t);
                END IF;
            END LOOP;
        END $$;
        """ % {"tables": _arr(TABLES)}
    )


def _arr(names: Sequence[str]) -> str:
    return "ARRAY[" + ", ".join(f"'{n}'" for n in names) + "]"
