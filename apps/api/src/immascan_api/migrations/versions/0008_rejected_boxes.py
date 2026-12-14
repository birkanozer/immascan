"""deleted face boxes are remembered per photo so detection does not bring them back

Revision ID: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade() -> None:
    op.add_column("photos", sa.Column("rejected_boxes", sa.JSON))


def downgrade() -> None:
    with op.batch_alter_table("photos") as b:
        b.drop_column("rejected_boxes")
