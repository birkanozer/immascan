"""per-scan choice of automatic colour correction

Revision ID: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.add_column("scans", sa.Column("auto_colour", sa.Boolean))


def downgrade() -> None:
    op.drop_column("scans", "auto_colour")
