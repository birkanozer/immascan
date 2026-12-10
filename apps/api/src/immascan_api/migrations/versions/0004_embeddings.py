"""image embeddings for near-duplicates (photos and export hashes), and the duplicate's reason

Revision ID: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    for table in ("photos", "export_hashes"):
        op.add_column(table, sa.Column("embedding", sa.LargeBinary))
        op.add_column(table, sa.Column("embedding_model", sa.String))
    op.add_column("photos", sa.Column("duplicate_reason", sa.String))


def downgrade() -> None:
    op.drop_column("photos", "duplicate_reason")
    for table in ("photos", "export_hashes"):
        op.drop_column(table, "embedding_model")
        op.drop_column(table, "embedding")
