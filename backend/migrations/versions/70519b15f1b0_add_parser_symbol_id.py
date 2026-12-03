
"""Add parser symbol ID to symbols."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "70519b15f1b0"
down_revision: Union[str, Sequence[str], None] = "a26b4f32ea66"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "symbols",
        sa.Column("parser_symbol_id", sa.Text(), nullable=True),
    )

    op.create_index(
        "uq_symbols_repo_parser_symbol_id",
        "symbols",
        ["repo_id", "parser_symbol_id"],
        unique=True,
        postgresql_where=sa.text("parser_symbol_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_symbols_repo_parser_symbol_id",
        table_name="symbols",
    )

    op.drop_column("symbols", "parser_symbol_id")
