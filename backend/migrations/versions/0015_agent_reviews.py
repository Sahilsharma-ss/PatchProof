"""Agent reviews and LLM usage: `agent_reviews`, `agent_runs`, `agent_llm_calls` (docs/30, L0). LOCAL ONLY until approved.

Revision ID: 0015
Revises: 0014

  * agent_reviews   one review of one pull request at pinned commits (head sha + MAIN generation): who or what triggered
                    it, its status, the limits it ran under, the shared context's statistics and totals of every agent run.
  * agent_runs      one agent inside one review: provider, model, prompt version, status, counters, its result (JSON).
  * agent_llm_calls one row per LLM request (also failed ones, with an error code): tokens by class, estimated cost, latency,
                    the model that answered. repo_id, user, agent and pr_number are copied onto it so usage per repository,
                    user, agent and pull request is one indexed scan.

Statuses: PENDING | RUNNING | COMPLETED | INCOMPLETE | BUDGET_EXHAUSTED | FAILED. Costs are estimates (numeric, USD); a call
whose model has no known price stores cost NULL and is counted in cost_unknown_calls.

Derived data, like 0011: deleting a repository deletes its reviews. RLS on and no privileges for the API roles (0004/0008).
Findings (L3) and tool-call traces (L2) get their own migration with those stages.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0015"
down_revision: Union[str, Sequence[str], None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATUS = "('PENDING','RUNNING','COMPLETED','INCOMPLETE','BUDGET_EXHAUSTED','FAILED')"
_COUNTERS = """
        llm_calls          integer NOT NULL DEFAULT 0,
        tool_calls         integer NOT NULL DEFAULT 0,
        input_tokens       bigint  NOT NULL DEFAULT 0,
        output_tokens      bigint  NOT NULL DEFAULT 0,
        cache_read_tokens  bigint  NOT NULL DEFAULT 0,
        cache_write_tokens bigint  NOT NULL DEFAULT 0,
        cost_usd           numeric(14,6) NOT NULL DEFAULT 0,
        cost_unknown_calls integer NOT NULL DEFAULT 0,
        llm_latency_ms     bigint  NOT NULL DEFAULT 0,"""
_TABLES = ("agent_llm_calls", "agent_runs", "agent_reviews")


def upgrade() -> None:
    op.execute(f"""
    CREATE TABLE agent_reviews (
        review_id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        repo_id              uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        pr_number            integer NOT NULL,
        head_sha             varchar(40),
        base_commit_sha      varchar(40),
        base_generation      bigint,
        trigger              varchar(10) NOT NULL,
        triggered_by_user_id uuid REFERENCES users(user_id) ON DELETE SET NULL,
        status               varchar(16) NOT NULL DEFAULT 'PENDING',
        status_reason        varchar(40),
        agents               jsonb NOT NULL DEFAULT '[]'::jsonb,
        limits               jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        context_stats        jsonb,{_COUNTERS}
        error                text,
        created_at           timestamptz NOT NULL DEFAULT now(),
        started_at           timestamptz,
        finished_at          timestamptz,
        CONSTRAINT agent_reviews_status_check CHECK (status IN {_STATUS}),
        CONSTRAINT agent_reviews_trigger_check CHECK (trigger IN ('MANUAL','WEBHOOK','CLI','TEST')),
        CONSTRAINT agent_reviews_pr_check CHECK (pr_number > 0)
    );
    CREATE INDEX ix_agent_reviews_repo ON agent_reviews (repo_id, created_at DESC);
    CREATE INDEX ix_agent_reviews_repo_pr ON agent_reviews (repo_id, pr_number, created_at DESC);
    CREATE INDEX ix_agent_reviews_user ON agent_reviews (triggered_by_user_id, created_at DESC);

    CREATE TABLE agent_runs (
        run_id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        review_id       uuid NOT NULL REFERENCES agent_reviews(review_id) ON DELETE CASCADE,
        repo_id         uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        agent           varchar(24) NOT NULL,
        seq             smallint NOT NULL,
        provider        varchar(24),
        model           varchar(64),
        prompt_version  varchar(24),
        status          varchar(16) NOT NULL DEFAULT 'PENDING',
        status_reason   varchar(40),{_COUNTERS}
        wall_ms         bigint,
        limits          jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        summary         text,
        result          jsonb,
        error           text,
        created_at      timestamptz NOT NULL DEFAULT now(),
        started_at      timestamptz,
        finished_at     timestamptz,
        CONSTRAINT agent_runs_status_check CHECK (status IN {_STATUS}),
        CONSTRAINT agent_runs_review_seq UNIQUE (review_id, seq)
    );
    CREATE INDEX ix_agent_runs_repo_agent ON agent_runs (repo_id, agent, created_at DESC);

    CREATE TABLE agent_llm_calls (
        call_id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        run_id               uuid NOT NULL REFERENCES agent_runs(run_id) ON DELETE CASCADE,
        review_id            uuid NOT NULL REFERENCES agent_reviews(review_id) ON DELETE CASCADE,
        repo_id              uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
        triggered_by_user_id uuid REFERENCES users(user_id) ON DELETE SET NULL,
        agent                varchar(24) NOT NULL,
        pr_number            integer NOT NULL,
        seq                  integer NOT NULL,
        provider             varchar(24) NOT NULL,
        requested_model      varchar(64) NOT NULL,
        served_model         varchar(64),
        input_tokens         integer NOT NULL DEFAULT 0,
        output_tokens        integer NOT NULL DEFAULT 0,
        cache_read_tokens    integer NOT NULL DEFAULT 0,
        cache_write_tokens   integer NOT NULL DEFAULT 0,
        estimated_input_tokens integer,
        cost_usd             numeric(14,6),
        latency_ms           integer,
        stop_reason          varchar(16),
        refusal_category     varchar(40),
        request_id           varchar(120),
        error_code           varchar(40),
        created_at           timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT agent_llm_calls_run_seq UNIQUE (run_id, seq)
    );
    CREATE INDEX ix_agent_llm_calls_repo ON agent_llm_calls (repo_id, created_at);
    CREATE INDEX ix_agent_llm_calls_user ON agent_llm_calls (triggered_by_user_id, created_at);
    CREATE INDEX ix_agent_llm_calls_review ON agent_llm_calls (review_id);

    DO $$
    DECLARE r text; t text;
    BEGIN
        FOREACH t IN ARRAY ARRAY['agent_reviews', 'agent_runs', 'agent_llm_calls'] LOOP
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
    op.execute("; ".join(f"DROP TABLE IF EXISTS {t}" for t in _TABLES))
