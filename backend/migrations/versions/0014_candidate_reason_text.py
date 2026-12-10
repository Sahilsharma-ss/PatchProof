"""reference_candidates.reason: varchar(40) -> text. LOCAL ONLY until approved.

Revision ID: 0014
Revises: 0013

A candidate's reason is resolution evidence, not a code: a source root path ("root:<path>"), a JavaScript lookup route
(`via`, up to 43 characters), a DOM document path, a SQL schema or table name, a CSS font value. Any of them can exceed
40 characters, and one oversized row aborted the whole reference-resolution pass of a scan (every reference stayed
PENDING). The evidence is kept whole instead of being cut.

varchar(n) -> text is binary compatible in PostgreSQL: no table rewrite, no data change, existing rows stay as they are.
The downgrade refuses (instead of truncating evidence) while any reason is longer than 40 characters.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0014"
down_revision: Union[str, Sequence[str], None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE reference_candidates ALTER COLUMN reason TYPE text")


def downgrade() -> None:
    op.execute("""
    DO $$
    DECLARE n bigint;
    BEGIN
        SELECT count(*) INTO n FROM reference_candidates WHERE length(reason) > 40;
        IF n > 0 THEN
            RAISE EXCEPTION 'cannot downgrade 0014: % candidate reason(s) are longer than 40 characters; '
                            'they would have to be truncated (rescan with 0013 code instead)', n;
        END IF;
    END $$;
    ALTER TABLE reference_candidates ALTER COLUMN reason TYPE varchar(40);
    """)
