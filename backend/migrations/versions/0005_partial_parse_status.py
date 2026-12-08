"""Allow files.parse_status = 'PARTIAL'.

Revision ID: 0005
Revises: 0004

A file with a syntax error used to be stored as FAILED and lose everything the parser had
recovered from it (for example a valid JSX file the grammar rejects because of a bare `&`
in text). PARTIAL keeps the recovered symbols and marks the file so it can be told apart.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW = "'PARSED', 'PARTIAL', 'FAILED', 'UNSUPPORTED', 'SKIPPED'"
OLD = "'PARSED', 'FAILED', 'UNSUPPORTED', 'SKIPPED'"


def upgrade() -> None:
    op.execute("ALTER TABLE files DROP CONSTRAINT files_parse_status_check")
    op.execute(f"ALTER TABLE files ADD CONSTRAINT files_parse_status_check CHECK (parse_status IN ({NEW}))")


def downgrade() -> None:
    # PARTIAL did not exist before; those files simply become PARSED again.
    op.execute("UPDATE files SET parse_status = 'PARSED' WHERE parse_status = 'PARTIAL'")
    op.execute("ALTER TABLE files DROP CONSTRAINT files_parse_status_check")
    op.execute(f"ALTER TABLE files ADD CONSTRAINT files_parse_status_check CHECK (parse_status IN ({OLD}))")
