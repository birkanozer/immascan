"""photos from discs (m36): photo_originals and known_files; photos.scan_id may be NULL (a disc
photo); disc_files gets the hash, the import error and `carved`; discs the state of the import,
and `lost` in the counts of the ones already listed.

Revision ID: 0018
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"


def upgrade() -> None:
    with op.batch_alter_table("photos") as b:
        b.alter_column("scan_id", existing_type=sa.String, nullable=True)
    op.create_table(
        "photo_originals",
        sa.Column(
            "photo_id", sa.String, sa.ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("disc_id", sa.String, sa.ForeignKey("discs.id", ondelete="SET NULL")),
        sa.Column("path", sa.String, nullable=False),
        sa.Column("offset", sa.Integer),
        sa.Column("sha256", sa.String, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("format", sa.String, nullable=False),
        sa.Column("source_path", sa.String),
        sa.Column("width", sa.Integer, nullable=False),
        sa.Column("height", sa.Integer, nullable=False),
        sa.Column("orientation", sa.Integer, nullable=False),
        sa.Column("taken_at", sa.String),
        sa.Column("file_date", sa.String),
        sa.Column("camera", sa.String),
        sa.Column("lat", sa.Float),
        sa.Column("lon", sa.Float),
        sa.Column("doubtful", sa.Boolean, nullable=False),
        sa.Column("hint_open", sa.Boolean, nullable=False),
        sa.Column("date_settled", sa.Boolean, nullable=False),
        sa.Column("place_settled", sa.Boolean, nullable=False),
        sa.Column("carved", sa.Boolean, nullable=False),
        sa.Column("bad", sa.JSON, nullable=False),
        sa.Column("damaged_bytes", sa.Integer, nullable=False),
        sa.Column("analysed", sa.Integer, nullable=False),
        sa.CheckConstraint("orientation BETWEEN 1 AND 8", name="photo_originals_orientation"),
        sa.CheckConstraint("analysed BETWEEN 0 AND 15", name="photo_originals_analysed"),
    )
    op.create_index("photo_originals_sha256", "photo_originals", ["sha256"])
    op.create_table(
        "known_files",
        sa.Column("sha256", sa.String, primary_key=True),
        sa.Column("why", sa.String, nullable=False),
        sa.Column("at", sa.String, nullable=False),
        sa.CheckConstraint("why IN ('exported', 'deleted')", name="known_files_why"),
    )
    op.add_column("disc_files", sa.Column("sha256", sa.String))
    op.add_column("disc_files", sa.Column("import_error", sa.String))
    op.add_column(
        "disc_files", sa.Column("carved", sa.Boolean, nullable=False, server_default=sa.false())
    )
    op.create_index("disc_files_disc_id_sha256", "disc_files", ["disc_id", "sha256"])
    op.add_column("discs", sa.Column("import_state", sa.JSON))
    op.execute(
        "UPDATE discs SET counts = json_set(counts, '$.lost', (SELECT COUNT(*) FROM disc_files f"
        " WHERE f.disc_id = discs.id AND f.size > 0 AND f.size <= f.damaged_bytes))"
        " WHERE json_type(counts) = 'object'"
    )
    op.add_column("exports", sa.Column("size", sa.Integer))


def downgrade() -> None:
    raise NotImplementedError("0018 has no way back: disc photos have no scan")
