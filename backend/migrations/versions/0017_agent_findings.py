"""Validated findings of agent runs (docs/30, L3). LOCAL ONLY until approved for Supabase.

Revision ID: 0017
Revises: 0016

  * agent_findings  one row per finding after validation at the pins and deduplication: SUSPECTED (evidence confirmed),
                    REJECTED_EVIDENCE (kept for the record, never reported) or VERIFIED (reserved; nothing produces it yet).
                    Evidence is stored per item with its validity and the lines where the quote really is.

RLS on and no privileges for the API roles, like 0015 and 0016. Deleting a repository, review or run deletes its findings.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0017"
down_revision: Union[str, Sequence[str], None] = "0016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE agent_findings (
        finding_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        run_id             uuid NOT NULL REFERENCES agent_runs(run_id) ON DELETE CASCADE,
        review_id          uuid NOT NULL REFERENCES agent_reviews(review_id) ON DELETE CASCADE,
        repo_id            uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        pr_number          integer NOT NULL,
        head_sha           varchar(64),
        agent              varchar(32) NOT NULL,
        seq                integer NOT NULL,
        local_id           varchar(64) NOT NULL,
        status             varchar(24) NOT NULL,
        category           varchar(40) NOT NULL,
        severity           varchar(16) NOT NULL,
        confidence         varchar(16) NOT NULL,
        pr_relation        varchar(16),
        title              text NOT NULL,
        explanation        text NOT NULL DEFAULT '',
        trigger_example    text,
        symbol             text,
        path               text NOT NULL,
        start_line         integer NOT NULL,
        end_line           integer NOT NULL,
        version            varchar(8) NOT NULL DEFAULT 'pr',
        evidence           jsonb NOT NULL DEFAULT '[]'::jsonb,
        affected_symbols   jsonb NOT NULL DEFAULT '[]'::jsonb,
        rejection_reasons  jsonb NOT NULL DEFAULT '[]'::jsonb,
        dedup_key          text NOT NULL,
        merged_from        jsonb NOT NULL DEFAULT '[]'::jsonb,
        merged_titles      jsonb NOT NULL DEFAULT '[]'::jsonb,
        created_at         timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT agent_findings_status_check CHECK (status IN ('SUSPECTED','REJECTED_EVIDENCE','VERIFIED')),
        CONSTRAINT agent_findings_version_check CHECK (version IN ('pr','base')),
        CONSTRAINT agent_findings_run_seq UNIQUE (run_id, seq)
    );
    CREATE INDEX ix_agent_findings_review ON agent_findings (review_id, seq);
    CREATE INDEX ix_agent_findings_repo ON agent_findings (repo_id, status, created_at DESC);

    DO $$
    DECLARE r text;
    BEGIN
        ALTER TABLE public.agent_findings ENABLE ROW LEVEL SECURITY;
        FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE ALL ON TABLE public.agent_findings FROM %I', r);
            END IF;
        END LOOP;
        REVOKE ALL ON TABLE public.agent_findings FROM PUBLIC;
    END $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent_findings")
