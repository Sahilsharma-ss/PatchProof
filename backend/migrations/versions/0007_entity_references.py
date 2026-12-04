"""Entity references: HTML, CSS, SQL and cross-language references.

Revision ID: 0007
Revises: 0006

Design: docs/17_Web_and_SQL_Design.md. Additive only: one new table, one new nullable column, and a CHECK that is
widened from "one of two" to "one of three". No existing row changes.

  * entity_references: the references of entities that are neither imports nor calls (same shape as `imports`:
    facts + derived resolution on one row, linked-iff-target and evidence CHECKs, a trigger that returns a link to
    PENDING when a foreign-key SET NULL removes its target).
  * reference_candidates.ref_id: the proven alternatives of an AMBIGUOUS entity reference.
  * same RLS lock-down as migrations 0004 and 0006.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: Union[str, Sequence[str], None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RESET_REF = """
CREATE FUNCTION reset_stale_entity_ref_link() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- Only for a foreign key's own SET NULL action (nested trigger depth); a client write that leaves a link
    -- without a target is rejected by the CHECK instead.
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
    op.create_table(
        "entity_references",
        sa.Column("ref_id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("repo_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("file_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_symbol_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ref_kind", sa.String(length=40), nullable=False),
        sa.Column("ref_name", sa.Text(), nullable=False),
        sa.Column("qualifier", sa.Text(), nullable=True),
        sa.Column("line_number", sa.Integer(), nullable=True),
        sa.Column("is_dynamic", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("target_file_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("target_symbol_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolution", sa.String(length=20), server_default=sa.text("'PENDING'"), nullable=False),
        sa.Column("resolution_method", sa.String(length=50), nullable=True),
        sa.Column("candidate_count", sa.Integer(), nullable=True),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reason_code", sa.String(length=40), nullable=True),
        sa.Column("resolver_version", sa.SmallInteger(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("extra", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("resolution IN ('PENDING', 'EXACT', 'INFERRED', 'AMBIGUOUS', 'EXTERNAL', 'UNRESOLVED')",
                           name="entity_references_resolution_check"),
        sa.CheckConstraint(
            "(resolution IN ('EXACT', 'INFERRED')) = (target_file_id IS NOT NULL OR target_symbol_id IS NOT NULL)",
            name="entity_references_linked_iff_target"),
        sa.CheckConstraint("resolution = 'PENDING' OR (evidence IS NOT NULL AND jsonb_typeof(evidence) = 'object')",
                           name="entity_references_evidence_present"),
        sa.ForeignKeyConstraint(["repo_id", "file_id"], ["files.repo_id", "files.file_id"],
                                name="fk_entity_refs_file", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repo_id", "source_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                                name="fk_entity_refs_source_symbol", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repo_id", "target_file_id"], ["files.repo_id", "files.file_id"],
                                name="fk_entity_refs_target_file", ondelete="SET NULL (target_file_id)"),
        sa.ForeignKeyConstraint(["repo_id", "target_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                                name="fk_entity_refs_target_symbol", ondelete="SET NULL (target_symbol_id)"),
        sa.PrimaryKeyConstraint("ref_id"),
        sa.UniqueConstraint("repo_id", "ref_id", name="unique_repo_ref_id"),
    )
    op.create_index("ix_entity_refs_repo_file", "entity_references", ["repo_id", "file_id"])
    op.create_index("ix_entity_refs_repo_source_symbol", "entity_references", ["repo_id", "source_symbol_id"])
    op.create_index("ix_entity_refs_repo_target_symbol", "entity_references", ["repo_id", "target_symbol_id"])
    op.create_index("ix_entity_refs_repo_target_file", "entity_references", ["repo_id", "target_file_id"])
    op.create_index("ix_entity_refs_repo_kind", "entity_references", ["repo_id", "ref_kind"])
    op.create_index("ix_entity_refs_pending", "entity_references", ["repo_id"],
                    postgresql_where=sa.text("resolution = 'PENDING'"))

    op.execute(RESET_REF)
    op.execute("CREATE TRIGGER trg_entity_refs_reset_stale_link BEFORE UPDATE OF target_file_id, target_symbol_id "
               "ON entity_references FOR EACH ROW EXECUTE FUNCTION reset_stale_entity_ref_link()")

    op.add_column("reference_candidates", sa.Column("ref_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_candidates_ref", "reference_candidates", "entity_references",
                          ["repo_id", "ref_id"], ["repo_id", "ref_id"], ondelete="CASCADE")
    op.drop_constraint("candidates_one_reference", "reference_candidates")
    op.create_check_constraint(
        "candidates_one_reference", "reference_candidates",
        "(call_id IS NOT NULL)::int + (import_id IS NOT NULL)::int + (ref_id IS NOT NULL)::int = 1")
    op.create_index("uq_candidates_ref_rank", "reference_candidates", ["ref_id", "rank"], unique=True,
                    postgresql_where=sa.text("ref_id IS NOT NULL"))
    op.create_index("ix_candidates_repo_ref", "reference_candidates", ["repo_id", "ref_id"])

    # relationship types: STYLES = a CSS selector statically matches an HTML element, STYLES_JSX = it may style an element of a JSX / TSX component
    op.drop_constraint("relationships_type_check", "relationships")
    op.create_check_constraint(
        "relationships_type_check", "relationships",
        "relationship_type IN ('INHERITS', 'IMPLEMENTS', 'OVERRIDES', 'TESTS', 'REFERENCES', 'EXPORTS', 'STYLES', 'STYLES_JSX')")

    op.execute(
        """
        DO $$
        DECLARE r text;
        BEGIN
            ALTER TABLE public.entity_references ENABLE ROW LEVEL SECURITY;
            FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('REVOKE ALL ON TABLE public.entity_references FROM %I', r);
                    EXECUTE format('REVOKE ALL ON FUNCTION public.reset_stale_entity_ref_link() FROM %I', r);
                END IF;
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM relationships WHERE relationship_type IN ('STYLES', 'STYLES_JSX')")
    op.drop_constraint("relationships_type_check", "relationships")
    op.create_check_constraint(
        "relationships_type_check", "relationships",
        "relationship_type IN ('INHERITS', 'IMPLEMENTS', 'OVERRIDES', 'TESTS', 'REFERENCES', 'EXPORTS')")
    op.drop_index("ix_candidates_repo_ref", "reference_candidates")
    op.drop_index("uq_candidates_ref_rank", "reference_candidates")
    op.drop_constraint("candidates_one_reference", "reference_candidates")
    op.execute("DELETE FROM reference_candidates WHERE ref_id IS NOT NULL")
    op.create_check_constraint("candidates_one_reference", "reference_candidates",
                               "(call_id IS NOT NULL) <> (import_id IS NOT NULL)")
    op.drop_constraint("fk_candidates_ref", "reference_candidates", type_="foreignkey")
    op.drop_column("reference_candidates", "ref_id")
    op.execute("DROP TRIGGER trg_entity_refs_reset_stale_link ON entity_references")
    op.execute("DROP FUNCTION reset_stale_entity_ref_link()")
    op.drop_table("entity_references")
