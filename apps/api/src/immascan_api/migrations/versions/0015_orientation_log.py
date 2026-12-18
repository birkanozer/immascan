"""orientation_log: the cut's orientation guesses while Settings > Debug is on (m32), and whether
the user kept or changed each one. Ids and numbers only; no foreign keys, so a row outlives its
photo.

Revision ID: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"


def upgrade() -> None:
    op.create_table(
        "orientation_log",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("photo_id", sa.String, nullable=False),
        sa.Column("scan_id", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.Column("rotation", sa.Integer, nullable=False),
        sa.Column("unsure", sa.Boolean, nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.Column("final_rotation", sa.Integer),
        sa.Column("settled_at", sa.String),
    )
    op.create_index("orientation_log_photo_id", "orientation_log", ["photo_id"])


def downgrade() -> None:
    op.drop_table("orientation_log")
