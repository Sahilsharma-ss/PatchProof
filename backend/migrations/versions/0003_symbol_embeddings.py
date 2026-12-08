"""symbol_embeddings (created but unused for now; needs the pgvector extension).

Revision ID: 0003
Revises: 0002

Keyed by body_hash rather than symbol_id so an unchanged function keeps its
vector across rescans and across MAIN / PR layers. The dimension is a
placeholder until an embedding model is chosen; changing it means recreating
the column, which is cheap while the table is empty.

If pgvector is not available on the server this migration does nothing, so the
rest of the schema is unaffected.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EMBEDDING_DIM = 1536


def upgrade() -> None:
    bind = op.get_bind()
    available = bind.exec_driver_sql(
        "SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"
    ).scalar()
    if not available:
        print("pgvector is not available on this server; skipping symbol_embeddings.")
        return

    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        f"""
        CREATE TABLE symbol_embeddings (
            repo_id    uuid NOT NULL REFERENCES repositories(repo_id) ON DELETE CASCADE,
            body_hash  varchar(64) NOT NULL,
            model      varchar(100) NOT NULL,
            embedding  vector({EMBEDDING_DIM}) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (repo_id, body_hash, model)
        )
        """
    )
    # The vector index (HNSW) is created later, once the table holds data.


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS symbol_embeddings")
