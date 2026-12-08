"""Reference resolution: evidence, invariants, candidates, parser version.

Revision ID: 0006
Revises: 0005

Design: docs/08_Reference_Resolution_Design.md section 8. Adds no data and changes no existing value.

  * function_calls / imports: evidence, reason_code, resolver_version, resolved_at (imports also
    candidate_count); relationships: evidence, resolver_version.
  * CHECKs: a call/import is linked (target present) exactly when it is EXACT or INFERRED, and every
    attempted resolution carries evidence. Existing rows are all PENDING, which satisfies both.
  * BEFORE UPDATE triggers: when a foreign-key `SET NULL` removes the target of a linked reference (the
    target symbol or file was deleted), the reference returns to PENDING instead of violating the CHECK.
  * reference_candidates: the proven alternatives of an AMBIGUOUS reference.
  * files.parser_version, scans.resolution_stats.
  * RLS on the new table and revoked anon/authenticated rights (same lock-down as migration 0004).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: Union[str, Sequence[str], None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RESET_CALL = """
CREATE FUNCTION reset_stale_call_link() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- Depth > 1 means this UPDATE was issued by the foreign key's own SET NULL action (a nested trigger),
    -- not by a client: the target symbol was deleted. A client write that leaves a link without a target
    -- is NOT repaired here; the CHECK rejects it.
    IF pg_trigger_depth() > 1
       AND NEW.resolution IN ('EXACT', 'INFERRED')
       AND NEW.target_symbol_id IS NULL AND OLD.target_symbol_id IS NOT NULL THEN
        NEW.resolution := 'PENDING';
        NEW.resolution_method := NULL;
        NEW.candidate_count := NULL;
        NEW.evidence := NULL;
        NEW.reason_code := NULL;
        NEW.resolver_version := NULL;
        NEW.resolved_at := NULL;
    END IF;
    RETURN NEW;
END $$
"""

RESET_IMPORT = """
CREATE FUNCTION reset_stale_import_link() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- See reset_stale_call_link(): only for foreign-key SET NULL actions (nested trigger depth).
    IF pg_trigger_depth() > 1
       AND NEW.resolution IN ('EXACT', 'INFERRED')
       AND ((NEW.target_file_id IS NULL AND OLD.target_file_id IS NOT NULL)
            OR (NEW.target_symbol_id IS NULL AND OLD.target_symbol_id IS NOT NULL)) THEN
        NEW.resolution := 'PENDING';
        NEW.target_file_id := NULL;
        NEW.target_symbol_id := NULL;
        NEW.resolution_method := NULL;
        NEW.candidate_count := NULL;
        NEW.evidence := NULL;
        NEW.reason_code := NULL;
        NEW.resolver_version := NULL;
        NEW.resolved_at := NULL;
    END IF;
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    # ---- columns
    op.add_column("files", sa.Column("parser_version", sa.SmallInteger(), nullable=True))
    op.add_column("scans", sa.Column("resolution_stats", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    for table in ("function_calls", "imports"):
        op.add_column(table, sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
        op.add_column(table, sa.Column("reason_code", sa.String(length=40), nullable=True))
        op.add_column(table, sa.Column("resolver_version", sa.SmallInteger(), nullable=True))
        op.add_column(table, sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("imports", sa.Column("candidate_count", sa.Integer(), nullable=True))
    op.add_column("relationships", sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("relationships", sa.Column("resolver_version", sa.SmallInteger(), nullable=True))

    # ---- composite-FK targets and invariants
    op.create_unique_constraint("unique_repo_call_id", "function_calls", ["repo_id", "call_id"])
    op.create_unique_constraint("unique_repo_import_id", "imports", ["repo_id", "import_id"])
    op.create_check_constraint(
        "function_calls_linked_iff_target", "function_calls",
        "(resolution IN ('EXACT', 'INFERRED')) = (target_symbol_id IS NOT NULL)")
    op.create_check_constraint(
        "function_calls_evidence_present", "function_calls",
        "resolution = 'PENDING' OR (evidence IS NOT NULL AND jsonb_typeof(evidence) = 'object')")
    op.create_check_constraint(
        "imports_linked_iff_target", "imports",
        "(resolution IN ('EXACT', 'INFERRED')) = (target_file_id IS NOT NULL OR target_symbol_id IS NOT NULL)")
    op.create_check_constraint(
        "imports_evidence_present", "imports",
        "resolution = 'PENDING' OR (evidence IS NOT NULL AND jsonb_typeof(evidence) = 'object')")

    # ---- keep the invariant when a foreign-key SET NULL removes a target
    op.execute(RESET_CALL)
    op.execute("CREATE TRIGGER trg_calls_reset_stale_link BEFORE UPDATE OF target_symbol_id ON function_calls "
               "FOR EACH ROW EXECUTE FUNCTION reset_stale_call_link()")
    op.execute(RESET_IMPORT)
    op.execute("CREATE TRIGGER trg_imports_reset_stale_link BEFORE UPDATE OF target_file_id, target_symbol_id "
               "ON imports FOR EACH ROW EXECUTE FUNCTION reset_stale_import_link()")

    # ---- candidates of ambiguous references
    op.create_table(
        "reference_candidates",
        sa.Column("candidate_id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"),
                  nullable=False),
        sa.Column("repo_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("call_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("import_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("candidate_symbol_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("candidate_file_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("(call_id IS NOT NULL) <> (import_id IS NOT NULL)", name="candidates_one_reference"),
        sa.CheckConstraint("(candidate_symbol_id IS NOT NULL) <> (candidate_file_id IS NOT NULL)",
                           name="candidates_one_target"),
        sa.CheckConstraint("rank >= 0 AND rank < 10", name="candidates_rank_range"),
        sa.ForeignKeyConstraint(["repo_id", "call_id"], ["function_calls.repo_id", "function_calls.call_id"],
                                name="fk_candidates_call", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repo_id", "import_id"], ["imports.repo_id", "imports.import_id"],
                                name="fk_candidates_import", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repo_id", "candidate_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                                name="fk_candidates_symbol", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repo_id", "candidate_file_id"], ["files.repo_id", "files.file_id"],
                                name="fk_candidates_file", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("candidate_id"),
    )
    op.create_index("uq_candidates_call_rank", "reference_candidates", ["call_id", "rank"], unique=True,
                    postgresql_where=sa.text("call_id IS NOT NULL"))
    op.create_index("uq_candidates_import_rank", "reference_candidates", ["import_id", "rank"], unique=True,
                    postgresql_where=sa.text("import_id IS NOT NULL"))
    op.create_index("ix_candidates_repo_call", "reference_candidates", ["repo_id", "call_id"])
    op.create_index("ix_candidates_repo_import", "reference_candidates", ["repo_id", "import_id"])
    op.create_index("ix_candidates_repo_symbol", "reference_candidates", ["repo_id", "candidate_symbol_id"])
    op.create_index("ix_candidates_repo_file", "reference_candidates", ["repo_id", "candidate_file_id"])

    # ---- same lock-down as migration 0004 (Supabase exposes `public` through its REST API)
    op.execute(
        """
        DO $$
        DECLARE r text;
        BEGIN
            ALTER TABLE public.reference_candidates ENABLE ROW LEVEL SECURITY;
            FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('REVOKE ALL ON TABLE public.reference_candidates FROM %I', r);
                    EXECUTE format('REVOKE ALL ON FUNCTION public.reset_stale_call_link() FROM %I', r);
                    EXECUTE format('REVOKE ALL ON FUNCTION public.reset_stale_import_link() FROM %I', r);
                END IF;
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_table("reference_candidates")
    op.execute("DROP TRIGGER trg_imports_reset_stale_link ON imports")
    op.execute("DROP FUNCTION reset_stale_import_link()")
    op.execute("DROP TRIGGER trg_calls_reset_stale_link ON function_calls")
    op.execute("DROP FUNCTION reset_stale_call_link()")
    op.drop_constraint("imports_evidence_present", "imports")
    op.drop_constraint("imports_linked_iff_target", "imports")
    op.drop_constraint("function_calls_evidence_present", "function_calls")
    op.drop_constraint("function_calls_linked_iff_target", "function_calls")
    op.drop_constraint("unique_repo_import_id", "imports")
    op.drop_constraint("unique_repo_call_id", "function_calls")
    for col in ("resolver_version", "evidence"):
        op.drop_column("relationships", col)
    op.drop_column("imports", "candidate_count")
    for table in ("imports", "function_calls"):
        for col in ("resolved_at", "resolver_version", "reason_code", "evidence"):
            op.drop_column(table, col)
    op.drop_column("scans", "resolution_stats")
    op.drop_column("files", "parser_version")
