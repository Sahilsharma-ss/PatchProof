
"""Add JSONB extra columns to parser tables."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "a26b4f32ea66"
down_revision: Union[str, Sequence[str], None] = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = [
        "files",
        "imports",
        "symbols",
        "parameters",
        "variables",
        "function_calls",
    ]

    for table in tables:
        op.add_column(
            table,
            sa.Column(
                "extra",
                postgresql.JSONB(),
                nullable=True,
            ),
        )


def downgrade() -> None:
    tables = [
        "function_calls",
        "variables",
        "parameters",
        "symbols",
        "imports",
        "files",
    ]

    for table in tables:
        op.drop_column(table, "extra")
