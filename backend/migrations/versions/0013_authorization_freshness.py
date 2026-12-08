"""Authorization freshness (docs/23, section 10). LOCAL ONLY until approved.

Revision ID: 0013
Revises: 0012

  * user_repositories.verified_at / source / revoked_at: when a link was last verified against GitHub, by what, and when it was
    revoked. Existing links get verified_at = now() so nobody is locked out by the upgrade; they are re-verified on their next read
    after AUTH_TTL and are never honoured later than AUTH_MAX_STALE after their last verification.
  * repositories.access_state ACTIVE | REVOKED: indexing for a repository whose installation or repository access is gone is paused.
  * github_installations: what the reconciler last saw of each installation (state, account), for audit and for the next comparison.
  * access_events: append-only audit trail of every grant / revocation / reconciliation transition.
RLS on, no API-role grants (as every table since 0008).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0013"
down_revision: Union[str, Sequence[str], None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE user_repositories
        ADD COLUMN verified_at timestamptz NOT NULL DEFAULT now(),
        ADD COLUMN source varchar(16) NOT NULL DEFAULT 'CLONE',
        ADD COLUMN revoked_at timestamptz,
        ADD CONSTRAINT user_repositories_source_check CHECK (source IN ('CLONE','READ','LOGIN','RECONCILE','WEBHOOK'));
    CREATE INDEX ix_user_repositories_active ON user_repositories (repo_id) WHERE revoked_at IS NULL;

    ALTER TABLE repositories
        ADD COLUMN access_state varchar(8) NOT NULL DEFAULT 'ACTIVE',
        ADD CONSTRAINT repositories_access_state_check CHECK (access_state IN ('ACTIVE','REVOKED'));

    CREATE TABLE github_installations (
        installation_id bigint PRIMARY KEY,
        account_id      bigint,
        account_login   text,
        account_type    varchar(20),
        state           varchar(10) NOT NULL DEFAULT 'ACTIVE',
        checked_at      timestamptz NOT NULL DEFAULT now(),
        updated_at      timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT github_installations_state_check CHECK (state IN ('ACTIVE','SUSPENDED','DELETED'))
    );
    ALTER TABLE github_installations ENABLE ROW LEVEL SECURITY;

    CREATE TABLE access_events (
        event_id        bigserial PRIMARY KEY,
        at              timestamptz NOT NULL DEFAULT now(),
        event           varchar(24) NOT NULL,
        user_id         uuid,
        repo_id         uuid,
        installation_id bigint,
        source          varchar(16),
        reason          text,
        detail          jsonb NOT NULL DEFAULT '{}'::jsonb
    );
    CREATE INDEX ix_access_events_at ON access_events (at DESC);
    ALTER TABLE access_events ENABLE ROW LEVEL SECURITY;
    """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE IF EXISTS access_events;
    DROP TABLE IF EXISTS github_installations;
    ALTER TABLE repositories DROP CONSTRAINT IF EXISTS repositories_access_state_check, DROP COLUMN IF EXISTS access_state;
    DROP INDEX IF EXISTS ix_user_repositories_active;
    ALTER TABLE user_repositories DROP CONSTRAINT IF EXISTS user_repositories_source_check,
        DROP COLUMN IF EXISTS revoked_at, DROP COLUMN IF EXISTS source, DROP COLUMN IF EXISTS verified_at;
    """)
