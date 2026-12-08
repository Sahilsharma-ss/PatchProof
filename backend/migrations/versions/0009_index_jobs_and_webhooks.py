"""Durable index job queue and webhook delivery ledger (docs/23, sections 3.1 and 3.2).

Revision ID: 0009
Revises: 0008

Additive. Two new tables (RLS on, no API-role privileges; 0008's default privileges already withhold them) and three
nullable/defaulted columns on `repositories`.

  * index_jobs: one row per unit of indexing work. A partial unique index allows one RUNNING job per (repo, lane) and
    one QUEUED job per (repo, lane, kind), so enqueueing coalesces instead of piling up. `fence` increases on every
    claim; the publishing transaction checks it, so a worker that lost its lease can never publish.
  * webhook_deliveries: the ledger, keyed by GitHub's delivery id (redelivery is idempotent).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0009"
down_revision: Union[str, Sequence[str], None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE index_jobs (
        job_id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        repo_id         uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        kind            varchar(24) NOT NULL,
        lane            varchar(40) NOT NULL DEFAULT 'MAIN',
        status          varchar(12) NOT NULL DEFAULT 'QUEUED',
        priority        integer NOT NULL DEFAULT 100,
        target_ref      text,
        target_sha      varchar(40),
        attempts        integer NOT NULL DEFAULT 0,
        max_attempts    integer NOT NULL DEFAULT 5,
        run_after       timestamptz NOT NULL DEFAULT now(),
        lease_owner     text,
        lease_expires_at timestamptz,
        fence           bigint NOT NULL DEFAULT 0,
        payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
        last_error      text,
        created_at      timestamptz NOT NULL DEFAULT now(),
        started_at      timestamptz,
        finished_at     timestamptz,
        CONSTRAINT index_jobs_kind_check CHECK (kind IN
            ('INCREMENTAL','FULL','PR_OVERLAY','RECONCILE_REPO','RECONCILE_INSTALLATION','IMPACT')),
        CONSTRAINT index_jobs_status_check CHECK (status IN
            ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED','SUPERSEDED')),
        CONSTRAINT index_jobs_lease_check CHECK ((status = 'RUNNING') = (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL))
    );
    CREATE UNIQUE INDEX uq_index_jobs_one_running ON index_jobs (repo_id, lane) WHERE status = 'RUNNING';
    CREATE UNIQUE INDEX uq_index_jobs_one_queued ON index_jobs (repo_id, lane, kind) WHERE status = 'QUEUED';
    CREATE INDEX ix_index_jobs_claim ON index_jobs (priority, created_at) WHERE status = 'QUEUED';
    CREATE INDEX ix_index_jobs_lease ON index_jobs (lease_expires_at) WHERE status = 'RUNNING';
    ALTER TABLE index_jobs ENABLE ROW LEVEL SECURITY;

    CREATE TABLE webhook_deliveries (
        delivery_id     text PRIMARY KEY,
        event           varchar(40) NOT NULL,
        action          varchar(40),
        github_repo_id  bigint,
        installation_id bigint,
        received_at     timestamptz NOT NULL DEFAULT now(),
        payload_digest  varchar(64) NOT NULL,
        outcome         varchar(24) NOT NULL DEFAULT 'RECEIVED',
        job_id          uuid REFERENCES index_jobs(job_id) ON DELETE SET NULL
    );
    CREATE INDEX ix_webhook_deliveries_repo ON webhook_deliveries (github_repo_id, received_at);
    ALTER TABLE webhook_deliveries ENABLE ROW LEVEL SECURITY;

    ALTER TABLE repositories
        ADD COLUMN tracked_branch text,
        ADD COLUMN index_health varchar(12) NOT NULL DEFAULT 'OK',
        ADD COLUMN last_synced_at timestamptz,
        ADD CONSTRAINT repositories_index_health_check CHECK (index_health IN ('OK','DEGRADED','REBUILDING'));
    """)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE repositories DROP CONSTRAINT repositories_index_health_check,
        DROP COLUMN last_synced_at, DROP COLUMN index_health, DROP COLUMN tracked_branch;
    DROP TABLE webhook_deliveries;
    DROP TABLE index_jobs;
    """)
