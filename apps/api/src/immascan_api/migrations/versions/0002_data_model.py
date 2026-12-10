"""the rest of the data model (03-data-model.md)

Revision ID: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def fk(target: str, ondelete: str) -> sa.ForeignKey:
    return sa.ForeignKey(target, ondelete=ondelete)


def upgrade() -> None:
    op.create_table(
        "scanners",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("sane_device", sa.String),
        sa.Column("url", sa.String),
        sa.Column("tls_verify", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("capabilities", sa.JSON),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint("kind IN ('sane', 'escl_manual')", name="scanners_kind"),
    )
    op.create_table(
        "scans",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("source", sa.String, nullable=False),
        sa.Column("original_name", sa.String),
        sa.Column("path", sa.String, nullable=False),
        sa.Column("dpi", sa.Integer),
        sa.Column("width", sa.Integer, nullable=False),
        sa.Column("height", sa.Integer, nullable=False),
        sa.Column("bit_depth", sa.Integer),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint("source IN ('scan', 'import')", name="scans_source"),
        sa.CheckConstraint("status IN ('new', 'split', 'done')", name="scans_status"),
    )
    op.create_index("scans_status", "scans", ["status"])
    op.create_table(
        "places",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("source", sa.String, nullable=False),
        sa.Column("source_ref", sa.String),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint("source IN ('geonames', 'nominatim', 'map')", name="places_source"),
    )
    op.create_table(
        "photos",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("scan_id", sa.String, fk("scans.id", "CASCADE"), nullable=False),
        sa.Column("index", sa.Integer, nullable=False),
        sa.Column("rect", sa.JSON, nullable=False),
        sa.Column("master_path", sa.String, nullable=False),
        sa.Column("rotation", sa.Integer, nullable=False),
        sa.Column("orientation_unsure", sa.Boolean, nullable=False),
        sa.Column("deskew_deg", sa.Float, nullable=False),
        sa.Column("colour", sa.JSON),
        sa.Column("dust", sa.JSON),
        sa.Column("render_path", sa.String),
        sa.Column("phash", sa.String),
        sa.Column("dhash", sa.String),
        sa.Column("duplicate_of", sa.String),
        sa.Column("duplicate_level", sa.String),
        sa.Column("date_kind", sa.String, nullable=False),
        sa.Column("date_from", sa.String),
        sa.Column("date_to", sa.String),
        sa.Column("date_text", sa.String),
        sa.Column("place_name", sa.String),
        sa.Column("lat", sa.Float),
        sa.Column("lon", sa.Float),
        sa.Column("place_id", sa.String, fk("places.id", "SET NULL")),
        sa.Column("description", sa.Text),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("exported_at", sa.String),
        sa.Column("created_at", sa.String, nullable=False),
        sa.Column("updated_at", sa.String, nullable=False),
        sa.CheckConstraint("rotation IN (0, 90, 180, 270)", name="photos_rotation"),
        sa.CheckConstraint(
            "date_kind IN ('exact', 'month', 'year', 'season', 'decade', 'range', 'none')",
            name="photos_date_kind",
        ),
        sa.CheckConstraint(
            "status IN ('processing', 'review', 'ready', 'exported')", name="photos_status"
        ),
    )
    op.create_index("photos_scan_id", "photos", ["scan_id"])
    op.create_index("photos_place_id", "photos", ["place_id"])
    op.create_index("photos_status", "photos", ["status"])
    op.create_table(
        "people",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("note", sa.Text),
        sa.Column("birth_year", sa.Integer),
        sa.Column("created_at", sa.String, nullable=False),
    )
    op.create_table(
        "face_samples",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("person_id", sa.String, fk("people.id", "SET NULL")),
        sa.Column("stage", sa.String, nullable=False),
        sa.Column("crop_path", sa.String, nullable=False),
        sa.Column("source_photo_id", sa.String, fk("photos.id", "SET NULL")),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint(
            "stage IN ('childhood', 'youth', 'adulthood', 'unknown')", name="face_samples_stage"
        ),
    )
    op.create_index("face_samples_person_id", "face_samples", ["person_id"])
    op.create_index("face_samples_source_photo_id", "face_samples", ["source_photo_id"])
    op.create_table(
        "face_embeddings",
        sa.Column("sample_id", sa.String, fk("face_samples.id", "CASCADE"), primary_key=True),
        sa.Column("model_id", sa.String, primary_key=True),
        sa.Column("vector", sa.LargeBinary, nullable=False),
    )
    op.create_table(
        "photo_faces",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("photo_id", sa.String, fk("photos.id", "CASCADE"), nullable=False),
        sa.Column("box", sa.JSON, nullable=False),
        sa.Column("sample_id", sa.String, fk("face_samples.id", "CASCADE"), nullable=False),
        sa.Column("confirmed", sa.Boolean, nullable=False),
    )
    op.create_index("photo_faces_photo_id", "photo_faces", ["photo_id"])
    op.create_index("photo_faces_sample_id", "photo_faces", ["sample_id"])
    op.create_table(
        "export_targets",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("config", sa.JSON, nullable=False),
        sa.Column("secret", sa.LargeBinary),
        sa.CheckConstraint(
            "kind IN ('folder', 'smb', 'ftp', 'sftp', 'immich')", name="export_targets_kind"
        ),
    )
    op.create_table(
        "exports",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("photo_id", sa.String, fk("photos.id", "CASCADE"), nullable=False),
        sa.Column("target_id", sa.String, fk("export_targets.id", "CASCADE"), nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("error", sa.Text),
        sa.Column("remote_ref", sa.String),
        sa.Column("finished_at", sa.String),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')", name="exports_status"
        ),
    )
    op.create_index("exports_photo_id", "exports", ["photo_id"])
    op.create_index("exports_target_id", "exports", ["target_id"])
    op.create_index("exports_status", "exports", ["status"])
    op.create_table(
        "export_hashes",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("phash", sa.String, nullable=False),
        sa.Column("dhash", sa.String, nullable=False),
        sa.Column("exported_at", sa.String, nullable=False),
        sa.Column("label", sa.String),
    )
    op.create_table(
        "geo_packs",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("downloaded_at", sa.String, nullable=False),
        sa.Column("rows", sa.Integer, nullable=False),
    )
    # raw SQL: SQLAlchemy cannot declare a virtual table; the UNINDEXED columns are payload
    op.execute(
        "CREATE VIRTUAL TABLE geo_names USING fts5(name, ascii, alt_names, admin1, country, "
        "lat UNINDEXED, lon UNINDEXED, population UNINDEXED, geonameid UNINDEXED, "
        "pack UNINDEXED)"
    )
    op.create_table(
        "tile_regions",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("bbox", sa.JSON, nullable=False),
        sa.Column("path", sa.String, nullable=False),
        sa.Column("bytes", sa.Integer, nullable=False),
        sa.Column("downloaded_at", sa.String, nullable=False),
    )
    op.create_table(
        "models",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("location", sa.String, nullable=False),
        sa.Column("url", sa.String),
        sa.Column("licence", sa.String),
        sa.Column("healthy_at", sa.String),
        sa.CheckConstraint("kind IN ('detect', 'embed', 'inpaint')", name="models_kind"),
        sa.CheckConstraint("location IN ('builtin', 'runner')", name="models_location"),
    )
