"""exports.sidecar (m37): the size of the XMP file sent beside a video, to know it again;
exports.agreed: the user's yes to send an original that keeps what was taken back,
as a digest of what the user saw then.

Revision ID: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"


def upgrade() -> None:
    op.add_column("exports", sa.Column("sidecar", sa.Integer))
    op.add_column("exports", sa.Column("agreed", sa.String))


def downgrade() -> None:
    op.drop_column("exports", "agreed")
    op.drop_column("exports", "sidecar")
