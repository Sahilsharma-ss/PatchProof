"""Review jobs (docs/33): AGENT_REVIEW queue kind, the review <-> job link, pull request state. LOCAL ONLY until approved.

Revision ID: 0018
Revises: 0017

  * index_jobs.kind     + 'AGENT_REVIEW' (lane REVIEW:<n>): run the review agents on a pull request layer.
  * agent_reviews       + job_id / job_fence: the queue job (and the fence it held) that ran the review. The reaper uses it to
                        settle the reviews of a lost worker; a review is authoritative only if written under an unexpired lease.
                        + index (repo_id, pr_number, head_sha): "is this head already reviewed?".
  * pr_states           the last known state of each pull request from webhooks (open/closed, draft, head, GitHub updated_at).
                        Drafts and closed PRs are not reviewed automatically. Out-of-order deliveries never move it backwards.

Additive only: code written for 0017 keeps working (the ORM models do not map the new columns). RLS on and no privileges for the
API roles, like 0015-0017.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0018"
down_revision: Union[str, Sequence[str], None] = "0017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_KINDS = "('INCREMENTAL','FULL','PR_OVERLAY','RECONCILE_REPO','RECONCILE_INSTALLATION','IMPACT')"
_NEW_KINDS = "('INCREMENTAL','FULL','PR_OVERLAY','RECONCILE_REPO','RECONCILE_INSTALLATION','IMPACT','AGENT_REVIEW')"


def upgrade() -> None:
    op.execute(f"""
    ALTER TABLE index_jobs DROP CONSTRAINT index_jobs_kind_check;
    ALTER TABLE index_jobs ADD CONSTRAINT index_jobs_kind_check CHECK (kind IN {_NEW_KINDS});

    ALTER TABLE agent_reviews
        ADD COLUMN job_id    uuid REFERENCES index_jobs(job_id) ON DELETE SET NULL,
        ADD COLUMN job_fence bigint;
    CREATE INDEX ix_agent_reviews_job ON agent_reviews (job_id) WHERE job_id IS NOT NULL;
    CREATE INDEX ix_agent_reviews_head ON agent_reviews (repo_id, pr_number, head_sha);

    CREATE TABLE pr_states (
        repo_id            uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        pr_number          integer NOT NULL,
        state              varchar(8) NOT NULL,
        is_draft           boolean NOT NULL DEFAULT false,
        head_sha           varchar(40),
        base_ref           text,
        last_action        varchar(40),
        github_updated_at  timestamptz,
        updated_at         timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (repo_id, pr_number),
        CONSTRAINT pr_states_state_check CHECK (state IN ('OPEN','CLOSED')),
        CONSTRAINT pr_states_pr_check CHECK (pr_number > 0)
    );

    DO $$
    DECLARE r text;
    BEGIN
        ALTER TABLE public.pr_states ENABLE ROW LEVEL SECURITY;
        FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE ALL ON TABLE public.pr_states FROM %I', r);
            END IF;
        END LOOP;
        REVOKE ALL ON TABLE public.pr_states FROM PUBLIC;
    END $$;
    """)


def downgrade() -> None:
    op.execute(f"""
    DROP TABLE IF EXISTS pr_states;
    DROP INDEX IF EXISTS ix_agent_reviews_head;
    DROP INDEX IF EXISTS ix_agent_reviews_job;
    ALTER TABLE agent_reviews DROP COLUMN IF EXISTS job_fence, DROP COLUMN IF EXISTS job_id;
    DELETE FROM index_jobs WHERE kind = 'AGENT_REVIEW';
    ALTER TABLE index_jobs DROP CONSTRAINT index_jobs_kind_check;
    ALTER TABLE index_jobs ADD CONSTRAINT index_jobs_kind_check CHECK (kind IN {_OLD_KINDS});
    """)
