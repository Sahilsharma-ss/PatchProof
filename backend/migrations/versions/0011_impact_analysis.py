"""Impact analysis results: `impact_runs` and `impact_nodes` (docs/23, section 6.3). LOCAL ONLY until approved for live.

Revision ID: 0011
Revises: 0010

Impact is derived data: it is computed from a symbol delta over the stored graph and written only here, never into the
fact tables, so it can be recomputed or discarded freely (and a bug in the analysis cannot corrupt the RKB). Nodes are
identified by what they ARE (file path, qualified name, type, line) as well as by `symbol_id`, which has no foreign key:
a rewritten file gets new symbol ids, and a result must stay readable after that. RLS is on, no grants to API roles.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0011"
down_revision: Union[str, Sequence[str], None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE impact_runs (
        run_id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        repo_id         uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        kind            varchar(8) NOT NULL,
        snapshot_id     uuid,
        generation      bigint,
        base_commit_sha varchar(40),
        head_commit_sha varchar(40),
        pr_number       integer,
        analysis_version integer NOT NULL,
        status          varchar(10) NOT NULL DEFAULT 'RUNNING',
        truncated       boolean NOT NULL DEFAULT false,
        budgets         jsonb NOT NULL DEFAULT '{}'::jsonb,
        seed_count      integer NOT NULL DEFAULT 0,
        node_count      integer NOT NULL DEFAULT 0,
        error           text,
        started_at      timestamptz NOT NULL DEFAULT now(),
        finished_at     timestamptz,
        CONSTRAINT impact_runs_kind_check CHECK (kind IN ('COMMIT','PR')),
        CONSTRAINT impact_runs_status_check CHECK (status IN ('RUNNING','COMPLETED','FAILED'))
    );
    CREATE INDEX ix_impact_runs_repo ON impact_runs (repo_id, started_at DESC);
    ALTER TABLE impact_runs ENABLE ROW LEVEL SECURITY;

    CREATE TABLE impact_nodes (
        run_id          uuid NOT NULL REFERENCES impact_runs(run_id) ON DELETE CASCADE,
        node_ref        text NOT NULL,
        channel         varchar(8) NOT NULL,
        node_kind       varchar(6) NOT NULL,
        symbol_id       uuid,
        file_path       text,
        qualified_name  text,
        symbol_type     varchar(50),
        start_line      integer,
        state           varchar(10) NOT NULL,
        is_seed         boolean NOT NULL DEFAULT false,
        reason          text,
        via             varchar(24),
        origin_ref      text,
        distance        integer NOT NULL DEFAULT 0,
        truncated       boolean NOT NULL DEFAULT false,
        PRIMARY KEY (run_id, node_ref, channel),
        CONSTRAINT impact_nodes_channel_check CHECK (channel IN ('CONTRACT','BEHAVIOR')),
        CONSTRAINT impact_nodes_kind_check CHECK (node_kind IN ('SYMBOL','FILE')),
        CONSTRAINT impact_nodes_state_check CHECK (state IN ('UNCERTAIN','IMPACTED'))
    );
    CREATE INDEX ix_impact_nodes_state ON impact_nodes (run_id, state, distance);
    ALTER TABLE impact_nodes ENABLE ROW LEVEL SECURITY;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS impact_nodes; DROP TABLE IF EXISTS impact_runs;")
