"""agents, discs, disc_files: the disc reader (m35).

Revision ID: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("host", sa.String, nullable=False),
        sa.Column("key_hash", sa.String, nullable=False, unique=True),
        sa.Column("builtin", sa.Boolean, nullable=False),
        sa.Column("version", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
    )
    op.create_table(
        "discs",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("identity", sa.String, nullable=False, unique=True),
        sa.Column("label", sa.String),
        sa.Column("media", sa.String, nullable=False),
        sa.Column("info", sa.JSON, nullable=False),
        sa.Column("sector_bytes", sa.Integer, nullable=False),
        sa.Column("sectors", sa.Integer, nullable=False),
        sa.Column("want", sa.String),
        sa.Column("want_agent", sa.String, sa.ForeignKey("agents.id", ondelete="SET NULL")),
        sa.Column("want_drive", sa.String),
        sa.Column("run", sa.String),
        sa.Column("last_error", sa.String),
        sa.Column("last_read_at", sa.String),
        sa.Column("indexed_at", sa.String),
        sa.Column("counts", sa.JSON),
        sa.Column("warnings", sa.JSON),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint("media IN ('cd', 'dvd')", name="discs_media"),
        sa.CheckConstraint("want IN ('read', 'retry')", name="discs_want"),
    )
    op.create_table(
        "disc_files",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column(
            "disc_id", sa.String, sa.ForeignKey("discs.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("path", sa.String, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("mtime", sa.String),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("extents", sa.JSON, nullable=False),
        sa.Column("bad", sa.JSON, nullable=False),
        sa.Column("damaged_bytes", sa.Integer, nullable=False),
        sa.CheckConstraint("kind IN ('photo', 'video', 'other')", name="disc_files_kind"),
    )
    op.create_index("disc_files_disc_id_id", "disc_files", ["disc_id", "id"])


def downgrade() -> None:
    op.drop_table("disc_files")
    op.drop_table("discs")
    op.drop_table("agents")
