"""Versioned snapshots, tree digest, per-file interface digest and retry counters (docs/23, sections 5, 8, 11).

Revision ID: 0010
Revises: 0009

Additive: nullable or defaulted columns, and the snapshot `kind` checks widened from {MAIN, PR} to also allow the
shadow-rebuild states REBUILD and RETIRED (same shape rule as MAIN: no base snapshot, no PR number). The one-MAIN-per-
repository index is unchanged.

  * snapshots.index_generation: compare-and-swap counter, incremented by every publication;
  * snapshots.tree_digest: digest of the indexed (path, blob sha) set, verified after every apply;
  * files.interface_digest: digest of what other files' resolution can read from this file (declarations, imports,
    variables, parameters), so a body-only edit does not widen the re-resolution closure;
  * files.parse_attempts: consecutive failed extractions of the same blob (retry policy).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0010"
down_revision: Union[str, Sequence[str], None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE snapshots ADD COLUMN index_generation bigint NOT NULL DEFAULT 0,
                          ADD COLUMN tree_digest varchar(64);
    ALTER TABLE snapshots DROP CONSTRAINT snapshots_kind_check, DROP CONSTRAINT snapshots_kind_shape_check;
    ALTER TABLE snapshots ADD CONSTRAINT snapshots_kind_check CHECK (kind IN ('MAIN','PR','REBUILD','RETIRED')),
        ADD CONSTRAINT snapshots_kind_shape_check CHECK (
            (kind IN ('MAIN','REBUILD','RETIRED') AND base_snapshot_id IS NULL AND pr_number IS NULL)
            OR (kind = 'PR' AND base_snapshot_id IS NOT NULL AND pr_number IS NOT NULL));
    ALTER TABLE files ADD COLUMN interface_digest varchar(64),
                      ADD COLUMN parse_attempts smallint NOT NULL DEFAULT 0;
    """)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE files DROP COLUMN parse_attempts, DROP COLUMN interface_digest;
    DELETE FROM snapshots WHERE kind IN ('REBUILD','RETIRED');
    ALTER TABLE snapshots DROP CONSTRAINT snapshots_kind_shape_check, DROP CONSTRAINT snapshots_kind_check;
    ALTER TABLE snapshots ADD CONSTRAINT snapshots_kind_check CHECK (kind IN ('MAIN','PR')),
        ADD CONSTRAINT snapshots_kind_shape_check CHECK (
            (kind = 'MAIN' AND base_snapshot_id IS NULL AND pr_number IS NULL)
            OR (kind = 'PR' AND base_snapshot_id IS NOT NULL AND pr_number IS NOT NULL));
    ALTER TABLE snapshots DROP COLUMN tree_digest, DROP COLUMN index_generation;
    """)
