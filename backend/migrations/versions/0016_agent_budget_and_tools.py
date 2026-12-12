"""Budget reservations and tool-call traces for agent runs (docs/30, L2). LOCAL ONLY until approved.

Revision ID: 0016
Revises: 0015

  * agent_budget_reservations  the worst case of one LLM call in flight, reserved BEFORE the call under a per-repository and
                               per-user advisory lock, deleted in the same transaction that records the call's actual usage
                               (reconciliation). Repository and user limits count recorded usage plus every open reservation,
                               so concurrent reviews cannot together pass a limit. A reservation left by a crashed worker is
                               never released automatically: it stays counted (conservative) until its window ends.
  * agent_tool_calls           one row per tool call an agent made: tool, arguments (bounded JSON), outcome, size of the
                               result, latency. The trace behind the dashboard's tool counts and the review report.

RLS on and no privileges for the API roles, like 0015.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0016"
down_revision: Union[str, Sequence[str], None] = "0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("agent_tool_calls", "agent_budget_reservations")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE agent_budget_reservations (
        reservation_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        run_id               uuid NOT NULL REFERENCES agent_runs(run_id) ON DELETE CASCADE,
        review_id            uuid NOT NULL REFERENCES agent_reviews(review_id) ON DELETE CASCADE,
        repo_id              uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        triggered_by_user_id uuid REFERENCES users(user_id) ON DELETE SET NULL,
        tokens               bigint NOT NULL,
        cost_usd             numeric(14,6) NOT NULL,
        llm_calls            integer NOT NULL DEFAULT 1,
        created_at           timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT agent_budget_reservations_positive CHECK (tokens >= 0 AND cost_usd >= 0 AND llm_calls >= 0)
    );
    CREATE INDEX ix_agent_budget_reservations_repo ON agent_budget_reservations (repo_id, created_at);
    CREATE INDEX ix_agent_budget_reservations_user ON agent_budget_reservations (triggered_by_user_id, created_at);

    CREATE TABLE agent_tool_calls (
        tool_call_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        run_id         uuid NOT NULL REFERENCES agent_runs(run_id) ON DELETE CASCADE,
        review_id      uuid NOT NULL REFERENCES agent_reviews(review_id) ON DELETE CASCADE,
        repo_id        uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        turn           integer NOT NULL,
        seq            integer NOT NULL,
        tool           varchar(48) NOT NULL,
        arguments      jsonb NOT NULL DEFAULT '{}'::jsonb,
        outcome        varchar(16) NOT NULL,
        error_code     varchar(40),
        result_chars   integer NOT NULL DEFAULT 0,
        latency_ms     integer,
        created_at     timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT agent_tool_calls_outcome_check CHECK (outcome IN ('OK','ERROR','INVALID','DUPLICATE','REFUSED')),
        CONSTRAINT agent_tool_calls_run_seq UNIQUE (run_id, seq)
    );
    CREATE INDEX ix_agent_tool_calls_run ON agent_tool_calls (run_id, seq);
    CREATE INDEX ix_agent_tool_calls_repo ON agent_tool_calls (repo_id, created_at);

    DO $$
    DECLARE r text; t text;
    BEGIN
        FOREACH t IN ARRAY ARRAY['agent_budget_reservations', 'agent_tool_calls'] LOOP
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
            FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('REVOKE ALL ON TABLE public.%I FROM %I', t, r);
                END IF;
            END LOOP;
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC', t);
        END LOOP;
    END $$;
    """)


def downgrade() -> None:
    for t in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {t}")
