"""photos.printed: text read from the print's border (m30) and the date hint parsed from it,
until the user applies or dismisses it; printed_pending while the read is queued. Existing photos
stay NULL and not pending (no backfill).

Revision ID: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"


def upgrade() -> None:
    op.add_column("photos", sa.Column("printed", sa.JSON))
    op.add_column(
        "photos",
        sa.Column("printed_pending", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    with op.batch_alter_table("photos") as b:
        b.drop_column("printed_pending")
        b.drop_column("printed")
