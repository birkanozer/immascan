"""scanners managed in Settings: per-scanner presets; SANE rows keep their device model in
capabilities so `name` is the user's

Revision ID: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    op.add_column("scanners", sa.Column("presets", sa.JSON))
    op.execute(
        "UPDATE scanners SET capabilities = json_object('make_model', name) WHERE kind = 'sane'"
    )


def downgrade() -> None:
    op.drop_column("scanners", "presets")
