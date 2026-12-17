"""geo_coords.feature_class: the GeoNames feature class (P = populated place), so the nearest
place can prefer a village with no population figure over a populated area farther away. Rows
of packs installed before stay NULL until the pack is downloaded again.

Revision ID: 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade() -> None:
    op.add_column("geo_coords", sa.Column("feature_class", sa.String))


def downgrade() -> None:
    with op.batch_alter_table("geo_coords") as b:
        b.drop_column("feature_class")
