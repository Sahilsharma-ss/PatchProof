"""PR overlay support: base generation, resolution overrides and edge overrides (docs/23, section 9). LOCAL ONLY until approved.

Revision ID: 0012
Revises: 0011

A PR snapshot stores only the files the pull request touches. References and edges that belong to UNCHANGED files but
resolve differently under the overlay (a call that now reaches a new symbol, an import whose module was deleted) are not
written into MAIN's rows: they are stored here, keyed by the MAIN row they replace, and applied by the effective view
(`app/indexing/overlay_view.py`). MAIN is never written by a PR job.

  * snapshots.base_generation: MAIN's `index_generation` the overlay was built against. When MAIN moves, the overlay is
    stale and must not be served until rebuilt (a base commit sha alone does not pin mutable facts);
  * pr_resolution_overrides: one row per MAIN call/import/entity reference whose result differs under the PR;
  * pr_edge_overrides: for a MAIN symbol whose stored relationships of the types in `edge_types` (a comma-separated, sorted
    list: the types one resolver owns) or whose unresolved bases differ under the PR, the COMPLETE replacement set (an empty
    list means "no edges" of those types).
RLS on, no API-role grants. Both tables are removed with the PR snapshot (ON DELETE CASCADE).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0012"
down_revision: Union[str, Sequence[str], None] = "0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE snapshots ADD COLUMN base_generation bigint;

    CREATE TABLE pr_resolution_overrides (
        pr_snapshot_id   uuid NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
        kind             varchar(10) NOT NULL,
        ref_id           uuid NOT NULL,
        resolution       varchar(12) NOT NULL,
        target_file_id   uuid,
        target_symbol_id uuid,
        resolution_method varchar(60),
        reason_code      varchar(60),
        candidate_count  integer,
        evidence         jsonb,
        resolver_version integer,
        candidates       jsonb NOT NULL DEFAULT '[]'::jsonb,
        PRIMARY KEY (pr_snapshot_id, kind, ref_id),
        CONSTRAINT pr_resolution_overrides_kind_check CHECK (kind IN ('CALL','IMPORT','REFERENCE'))
    );
    ALTER TABLE pr_resolution_overrides ENABLE ROW LEVEL SECURITY;

    CREATE TABLE pr_edge_overrides (
        pr_snapshot_id   uuid NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
        source_symbol_id uuid NOT NULL,
        edge_types       text NOT NULL,
        edges            jsonb NOT NULL DEFAULT '[]'::jsonb,
        unresolved_bases jsonb NOT NULL DEFAULT '[]'::jsonb,
        PRIMARY KEY (pr_snapshot_id, source_symbol_id, edge_types)
    );
    ALTER TABLE pr_edge_overrides ENABLE ROW LEVEL SECURITY;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pr_edge_overrides; DROP TABLE IF EXISTS pr_resolution_overrides; "
               "ALTER TABLE snapshots DROP COLUMN IF EXISTS base_generation;")
