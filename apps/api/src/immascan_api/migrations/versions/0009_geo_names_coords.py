"""indexed coordinate side table for offline nearest-place lookup

Revision ID: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade() -> None:
    op.create_table(
        "geo_coords",
        sa.Column("pack", sa.String, primary_key=True),
        sa.Column("geonameid", sa.Integer, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("admin1", sa.String, nullable=False),
        sa.Column("country", sa.String, nullable=False),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("population", sa.Integer, nullable=False),
    )
    op.create_index("geo_coords_pack_lat_lon", "geo_coords", ["pack", "lat", "lon"])
    op.execute(
        "INSERT OR REPLACE INTO geo_coords"
        "(pack, geonameid, name, admin1, country, lat, lon, population) "
        "SELECT pack, CAST(geonameid AS INTEGER), name, admin1, country, "
        "CAST(lat AS REAL), CAST(lon AS REAL), CAST(population AS INTEGER) "
        "FROM geo_names"
    )


def downgrade() -> None:
    op.drop_index("geo_coords_pack_lat_lon", "geo_coords")
    op.drop_table("geo_coords")
