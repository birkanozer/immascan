"""albums with presets and bulk date/place, photo moves between albums, automatic face tags

Revision ID: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"


def fk(target: str) -> sa.ForeignKey:
    return sa.ForeignKey(target, ondelete="SET NULL")


def upgrade() -> None:
    op.create_table(
        "albums",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("presets", sa.JSON),
        sa.Column("date_kind", sa.String, nullable=False),
        sa.Column("date_from", sa.String),
        sa.Column("date_to", sa.String),
        sa.Column("date_text", sa.String),
        sa.Column("place_name", sa.String),
        sa.Column("lat", sa.Float),
        sa.Column("lon", sa.Float),
        sa.Column("place_id", sa.String, fk("places.id")),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint(
            "date_kind IN ('exact', 'month', 'year', 'season', 'decade', 'range', 'none')",
            name="albums_date_kind",
        ),
    )
    # batch mode rebuilds the tables (migrate() runs with foreign keys off, so nothing
    # cascades): SQLite cannot ALTER a constraint in, and an inline REFERENCES added by ALTER
    # loses its ON DELETE in reflection
    for table, col, target in (
        ("scans", "album_id", "albums"),
        ("photos", "album_id", "albums"),
        ("photo_faces", "auto_person_id", "people"),
    ):
        with op.batch_alter_table(table) as t:
            t.add_column(sa.Column(col, sa.String))
            t.create_foreign_key(f"{table}_{col}_fk", target, [col], ["id"], ondelete="SET NULL")
            if table == "photo_faces":
                t.add_column(sa.Column("rejected", sa.JSON))
            if table == "photos":
                for flag in ("date_from_album", "place_from_album"):
                    t.add_column(
                        sa.Column(flag, sa.Boolean, nullable=False, server_default=sa.false())
                    )
    op.create_index("photos_album_id", "photos", ["album_id"])


def downgrade() -> None:
    with op.batch_alter_table("photo_faces") as b:
        b.drop_column("auto_person_id")
        b.drop_column("rejected")
    op.drop_index("photos_album_id", "photos")
    with op.batch_alter_table("photos") as b:
        for col in ("album_id", "date_from_album", "place_from_album"):
            b.drop_column(col)
    with op.batch_alter_table("scans") as b:
        b.drop_column("album_id")
    op.drop_table("albums")
