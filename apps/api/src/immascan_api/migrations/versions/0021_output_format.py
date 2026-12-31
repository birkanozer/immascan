"""Output format (m41): scans.export_format, the user's choice for the scan (NULL: as the album);
scans.path_label and scans.fallback_from, the way it went and the first one that was not reachable;
exports.format, fixed when the send is started (NULL: a video, or a row from before).

Revision ID: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"


def upgrade() -> None:
    op.add_column("scans", sa.Column("export_format", sa.String))
    op.add_column("scans", sa.Column("path_label", sa.String))
    op.add_column("scans", sa.Column("fallback_from", sa.String))
    op.add_column("exports", sa.Column("format", sa.String))


def downgrade() -> None:
    op.drop_column("exports", "format")
    op.drop_column("scans", "fallback_from")
    op.drop_column("scans", "path_label")
    op.drop_column("scans", "export_format")
