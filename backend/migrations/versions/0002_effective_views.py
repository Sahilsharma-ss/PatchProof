"""Effective-state functions and graph views.

Revision ID: 0002
Revises: 0001
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


EFFECTIVE_FILES = """
CREATE FUNCTION effective_files(p_snapshot_id uuid) RETURNS SETOF files
LANGUAGE sql STABLE AS $$
    -- The layer's own files (a deleted file is hidden) ...
    SELECT f.*
    FROM files f
    JOIN snapshots s ON s.snapshot_id = p_snapshot_id AND s.repo_id = f.repo_id
    WHERE f.snapshot_id = p_snapshot_id
      AND f.change_type <> 'DELETED'
    UNION ALL
    -- ... plus every file of the base layer that the PR did not replace,
    -- delete or rename. For a MAIN snapshot this branch is empty.
    SELECT m.*
    FROM files m
    JOIN snapshots s ON s.snapshot_id = p_snapshot_id
                    AND s.kind = 'PR'
                    AND s.repo_id = m.repo_id
                    AND s.base_snapshot_id = m.snapshot_id
    WHERE NOT EXISTS (
        SELECT 1 FROM files p
        WHERE p.repo_id = m.repo_id
          AND p.snapshot_id = p_snapshot_id
          AND (p.file_path = m.file_path OR p.old_path = m.file_path)
    )
$$
"""

EFFECTIVE_SYMBOLS = """
CREATE FUNCTION effective_symbols(p_snapshot_id uuid) RETURNS SETOF symbols
LANGUAGE sql STABLE AS $$
    SELECT s.*
    FROM symbols s
    JOIN effective_files(p_snapshot_id) f
      ON f.repo_id = s.repo_id AND f.file_id = s.file_id
$$
"""

SYMBOL_EDGES = """
CREATE VIEW symbol_edges AS
    SELECT repo_id,
           source_symbol_id AS src_symbol_id,
           target_symbol_id AS dst_symbol_id,
           'CALLS'::text    AS kind,
           resolution,
           line_number
    FROM function_calls
    WHERE source_symbol_id IS NOT NULL AND target_symbol_id IS NOT NULL
    UNION ALL
    SELECT repo_id,
           source_symbol_id,
           target_symbol_id,
           relationship_type,
           resolution,
           line_number
    FROM relationships
    WHERE source_symbol_id IS NOT NULL
"""

FILE_DEPENDENCIES = """
CREATE VIEW file_dependencies AS
    SELECT repo_id,
           file_id        AS src_file_id,
           target_file_id AS dst_file_id,
           resolution,
           line_number
    FROM imports
    WHERE target_file_id IS NOT NULL
"""

# Calls from the proposed state whose target symbol lived in a file the PR
# replaced or deleted, and which no longer exists there under the same
# (path, qualified_name). Following a rename, the old path is accepted.
BROKEN_CALL_REFERENCES = """
CREATE FUNCTION broken_call_references(p_snapshot_id uuid)
RETURNS TABLE (
    call_id uuid,
    source_file_id uuid,
    source_symbol_id uuid,
    called_name text,
    line_number integer,
    missing_file_path text,
    missing_qualified_name text
)
LANGUAGE sql STABLE AS $$
    WITH ef AS MATERIALIZED (
        SELECT repo_id, file_id, file_path, old_path FROM effective_files(p_snapshot_id)
    )
    SELECT c.call_id, c.source_file_id, c.source_symbol_id, c.called_name::text,
           c.line_number, tf.file_path, ts.qualified_name
    FROM function_calls c
    JOIN ef caller ON caller.repo_id = c.repo_id AND caller.file_id = c.source_file_id
    JOIN symbols ts ON ts.repo_id = c.repo_id AND ts.symbol_id = c.target_symbol_id
    JOIN files tf ON tf.repo_id = ts.repo_id AND tf.file_id = ts.file_id
    WHERE NOT EXISTS (SELECT 1 FROM ef WHERE ef.repo_id = tf.repo_id AND ef.file_id = tf.file_id)
      AND NOT EXISTS (
          SELECT 1
          FROM symbols es
          JOIN ef ON ef.repo_id = es.repo_id AND ef.file_id = es.file_id
          WHERE es.repo_id = c.repo_id
            AND es.qualified_name = ts.qualified_name
            AND (ef.file_path = tf.file_path OR ef.old_path = tf.file_path)
      )
$$
"""


def upgrade() -> None:
    op.execute(EFFECTIVE_FILES)
    op.execute(EFFECTIVE_SYMBOLS)
    op.execute(SYMBOL_EDGES)
    op.execute(FILE_DEPENDENCIES)
    op.execute(BROKEN_CALL_REFERENCES)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS broken_call_references(uuid)")
    op.execute("DROP VIEW IF EXISTS file_dependencies")
    op.execute("DROP VIEW IF EXISTS symbol_edges")
    op.execute("DROP FUNCTION IF EXISTS effective_symbols(uuid)")
    op.execute("DROP FUNCTION IF EXISTS effective_files(uuid)")
