"""job owners and dispatcher beats: a running job belongs to one dispatcher run; a dispatcher
whose beat stops is dead and its jobs go back to the queue

Revision ID: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.add_column("jobs", sa.Column("owner", sa.String))
    op.create_table(
        "dispatchers",
        sa.Column("role", sa.String, primary_key=True),
        sa.Column("beat", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("dispatchers")
    op.drop_column("jobs", "owner")
