"""videos (m37): photos.media, the videos table, where and how long a face is seen in a video, and
which video a disc file belongs to. Every existing photo is a photo. Films that the index did not
know by their ending are videos now, no longer other files; the start of the app does the rest.

Revision ID: 0019
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"

# what `disc_files.KINDS` knew when this was written and did not know in 0018
FILMS = (
    "mod tod m2t ts tp trp mpe m2p m1v mpv mp2v evo divx xvid dv dif flv f4v qt webm 3g2 ogm ogv"
    " rm rmvb mxf"
)


def upgrade() -> None:
    with op.batch_alter_table("photos") as b:
        b.add_column(sa.Column("media", sa.String, nullable=False, server_default="photo"))
        b.create_check_constraint("photos_media", "media IN ('photo', 'video')")
    op.create_table(
        "videos",
        sa.Column(
            "photo_id", sa.String, sa.ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("container", sa.String, nullable=False),
        sa.Column("video_codec", sa.String, nullable=False),
        sa.Column("audio_codecs", sa.JSON, nullable=False),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("width", sa.Integer, nullable=False),
        sa.Column("height", sa.Integer, nullable=False),
        sa.Column("interlaced", sa.Boolean, nullable=False),
        sa.Column("export_as", sa.String, nullable=False),
        sa.Column("subtitles", sa.Boolean, nullable=False),
        sa.Column("scan", sa.String, nullable=False),
        sa.Column("scan_faces", sa.Boolean, nullable=False),
        sa.Column("position_ms", sa.Integer, nullable=False),
        sa.Column("tries", sa.Integer, nullable=False),
        sa.Column("scan_error", sa.String),
        sa.CheckConstraint("export_as IN ('mp4', 'mov', 'original')", name="videos_export_as"),
        sa.CheckConstraint("scan IN ('waiting', 'running', 'done', 'failed')", name="videos_scan"),
    )
    op.add_column("photo_faces", sa.Column("at_ms", sa.Integer))
    op.add_column("photo_faces", sa.Column("seconds", sa.Integer))
    op.add_column("disc_files", sa.Column("item", sa.String))
    endings = " OR ".join(f"path LIKE '%.{ending}'" for ending in FILMS.split())
    op.execute(  # not the side files of a Mac (._name)
        f"UPDATE disc_files SET kind = 'video' WHERE kind = 'other' AND ({endings})"
        " AND '/' || path NOT LIKE '%/.!_%' ESCAPE '!'"
    )
    video, other = (
        f"(SELECT COUNT(*) FROM disc_files f WHERE f.disc_id = discs.id AND f.kind = '{kind}')"
        for kind in ("video", "other")
    )
    op.execute(
        f"UPDATE discs SET counts = json_set(counts, '$.video', {video}, '$.other', {other})"
        " WHERE json_type(counts) = 'object'"
    )


def downgrade() -> None:
    raise NotImplementedError("0019 has no way back: a video is no photo")
