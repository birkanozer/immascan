"""ocr_log: the border-text reads while Settings > Debug is on (m33), and the date the user then
set. Ids, numbers and the text read; no foreign keys, so a row outlives its photo.

Revision ID: 0016
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"


def upgrade() -> None:
    op.create_table(
        "ocr_log",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("photo_id", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.Column("outcome", sa.String, nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.Column("final_precision", sa.String),
        sa.Column("final_from", sa.String),
        sa.Column("final_to", sa.String),
        sa.Column("settled_at", sa.String),
    )
    op.create_index("ocr_log_photo_id", "ocr_log", ["photo_id"])


def downgrade() -> None:
    op.drop_table("ocr_log")
