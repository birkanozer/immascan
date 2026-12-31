from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    false,
    text,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from immascan_api.db import new_id, now


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="jobs_status"),
        Index("jobs_status_id", "status", "id"),  # the dispatcher polls for the oldest queued job
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String, default=JobStatus.QUEUED)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[str] = mapped_column(String, default=now)
    started_at: Mapped[str | None] = mapped_column(String, default=None)
    finished_at: Mapped[str | None] = mapped_column(String, default=None)
    # `<dispatcher role>:<claim id>` of the run that holds it; a result or a destructive write
    # counts only while this still matches
    owner: Mapped[str | None] = mapped_column(String, default=None)


class Dispatcher(Base):
    """One row per dispatcher role (`api`, `worker`): `beat` goes up every tick while it lives.
    A counter, not a time: the Pi has no RTC and NTP may step the clock."""

    __tablename__ = "dispatchers"

    role: Mapped[str] = mapped_column(String, primary_key=True)
    beat: Mapped[int] = mapped_column(Integer, default=0)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


# Tables below follow plans/archive/20261209_2057_initial-specs/03-data-model.md. Paths are
# relative to the data dir. `geo_names` (FTS5) is a virtual table made in migration 0002 and
# is not mapped. Enum-like columns are plain text with a CHECK, like jobs.status.


class Scanner(Base):
    __tablename__ = "scanners"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String)
    presets: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # Scan page defaults
    created_at: Mapped[str] = mapped_column(String, default=now)


class ScannerPath(Base):
    __tablename__ = "scanner_paths"
    __table_args__ = (
        CheckConstraint("kind IN ('sane', 'escl_manual')", name="scanner_paths_kind"),
        Index("scanner_paths_scanner_id", "scanner_id"),
        Index("scanner_paths_serial", "serial"),
        Index(
            "scanner_paths_url_uniq",
            "url",
            unique=True,
            sqlite_where=text("url IS NOT NULL"),
        ),
        Index(
            "scanner_paths_sane_device_uniq",
            "sane_device",
            unique=True,
            sqlite_where=text("sane_device IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    scanner_id: Mapped[str] = mapped_column(ForeignKey("scanners.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String)
    sane_device: Mapped[str | None] = mapped_column(String, default=None)
    url: Mapped[str | None] = mapped_column(String, default=None)
    # self-signed certs are normal on LAN scanners; verification is off per configured device
    tls_verify: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # eSCL capabilities; SANE rows hold only {"make_model": the SANE display name}
    capabilities: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    # never logged or sent in API responses; used only to attach/merge paths of one device
    serial: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[str] = mapped_column(String, default=now)


class Album(Base):
    """A user album (m14). The built-in Default album has no row: `album_id IS NULL`."""

    __tablename__ = "albums"
    __table_args__ = (
        CheckConstraint(
            "date_kind IN ('exact', 'month', 'year', 'season', 'decade', 'range', 'none')",
            name="albums_date_kind",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String)
    presets: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    # bulk date and place: they fill empty photo fields only
    date_kind: Mapped[str] = mapped_column(String, default="none")
    date_from: Mapped[str | None] = mapped_column(String, default=None)
    date_to: Mapped[str | None] = mapped_column(String, default=None)
    date_text: Mapped[str | None] = mapped_column(String, default=None)
    place_name: Mapped[str | None] = mapped_column(String, default=None)
    lat: Mapped[float | None] = mapped_column(Float, default=None)
    lon: Mapped[float | None] = mapped_column(Float, default=None)
    place_id: Mapped[str | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[str] = mapped_column(String, default=now)


class Scan(Base):
    __tablename__ = "scans"
    __table_args__ = (
        CheckConstraint("source IN ('scan', 'import')", name="scans_source"),
        CheckConstraint("status IN ('new', 'split', 'done')", name="scans_status"),
        Index("scans_status", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String)
    original_name: Mapped[str | None] = mapped_column(String, default=None)
    path: Mapped[str] = mapped_column(String)
    dpi: Mapped[int | None] = mapped_column(Integer, default=None)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    bit_depth: Mapped[int | None] = mapped_column(Integer, default=None)
    status: Mapped[str] = mapped_column(String, default="new")
    # per-scan override of the setting `auto_colour` (None: follow the setting)
    auto_colour: Mapped[bool | None] = mapped_column(Boolean, default=None)
    album_id: Mapped[str | None] = mapped_column(
        ForeignKey("albums.id", ondelete="SET NULL"), default=None
    )
    export_format: Mapped[str | None] = mapped_column(String, default=None)  # None: as the album
    # the way it was scanned, and the first one that was not reachable (`scanners.PathLabel`)
    path_label: Mapped[str | None] = mapped_column(String, default=None)
    fallback_from: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[str] = mapped_column(String, default=now)

    @property
    def file_format(self) -> str:
        """Of the stored file, which is as received."""
        return {"jpg": "jpeg", "png": "png"}.get(self.path.rpartition(".")[2], "tiff")


class Place(Base):
    __tablename__ = "places"
    __table_args__ = (
        CheckConstraint("source IN ('geonames', 'nominatim', 'map')", name="places_source"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String)
    source_ref: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[str] = mapped_column(String, default=now)


class Photo(Base):
    __tablename__ = "photos"
    __table_args__ = (
        CheckConstraint("rotation IN (0, 90, 180, 270)", name="photos_rotation"),
        CheckConstraint(
            "date_kind IN ('exact', 'month', 'year', 'season', 'decade', 'range', 'none')",
            name="photos_date_kind",
        ),
        CheckConstraint(
            "status IN ('processing', 'review', 'ready', 'exported')", name="photos_status"
        ),
        CheckConstraint("media IN ('photo', 'video')", name="photos_media"),
        Index("photos_scan_id", "scan_id"),
        Index("photos_place_id", "place_id"),
        Index("photos_status", "status"),
        Index("photos_album_id", "album_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    # None: a photo from a disc (m36), with its file in `original`; `rect` is then the whole picture
    scan_id: Mapped[str | None] = mapped_column(
        ForeignKey("scans.id", ondelete="CASCADE"), default=None
    )
    # video: a disc photo whose file is a video (m37), with its row in `video`; `master_path` is
    # then its poster
    media: Mapped[str] = mapped_column(String, default="photo", server_default="photo")
    index: Mapped[int] = mapped_column(Integer)
    rect: Mapped[dict[str, Any]] = mapped_column(JSON)  # cx, cy, w, h, angle in scan px
    master_path: Mapped[str] = mapped_column(String)
    rotation: Mapped[int] = mapped_column(Integer, default=0)
    orientation_unsure: Mapped[bool] = mapped_column(Boolean, default=False)
    # boxes the user deleted, on the oriented photo (turned with it): detection skips them
    rejected_boxes: Mapped[list[dict[str, float]] | None] = mapped_column(JSON, default=None)
    deskew_deg: Mapped[float] = mapped_column(Float, default=0.0)
    colour: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    dust: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    render_path: Mapped[str | None] = mapped_column(String, default=None)
    phash: Mapped[str | None] = mapped_column(String, default=None)
    dhash: Mapped[str | None] = mapped_column(String, default=None)
    # a photo id or an export_hashes id, so no foreign key
    duplicate_of: Mapped[str | None] = mapped_column(String, default=None)
    duplicate_level: Mapped[str | None] = mapped_column(String, default=None)
    duplicate_reason: Mapped[str | None] = mapped_column(String, default=None)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)  # float32, unit
    embedding_model: Mapped[str | None] = mapped_column(String, default=None)
    date_kind: Mapped[str] = mapped_column(String, default="none")
    date_from: Mapped[str | None] = mapped_column(String, default=None)
    date_to: Mapped[str | None] = mapped_column(String, default=None)
    date_text: Mapped[str | None] = mapped_column(String, default=None)
    place_name: Mapped[str | None] = mapped_column(String, default=None)
    lat: Mapped[float | None] = mapped_column(Float, default=None)
    lon: Mapped[float | None] = mapped_column(Float, default=None)
    place_id: Mapped[str | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), default=None
    )
    description: Mapped[str | None] = mapped_column(Text, default=None)
    # border text (m30, ocr.py): {"lines": [...], "date": {kind, from, to, text} | None,
    # "date_line": str | None}; None: nothing read, or the user dismissed the hint
    printed: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    printed_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    album_id: Mapped[str | None] = mapped_column(  # None: the built-in Default album
        ForeignKey("albums.id", ondelete="SET NULL"), default=None
    )
    # the date / place value came from the album's bulk values (swapped when the album changes)
    date_from_album: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    place_from_album: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    status: Mapped[str] = mapped_column(String, default="processing")
    exported_at: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)

    original: Mapped[PhotoOriginal | None] = relationship(
        lazy="selectin", cascade="all, delete-orphan", passive_deletes=True
    )
    video: Mapped[Video | None] = relationship(
        lazy="selectin", cascade="all, delete-orphan", passive_deletes=True
    )


class PhotoOriginal(Base):
    """The file a disc photo came as (m36), 1:1 with its photo; `photos.master_path` is that file,
    never rewritten."""

    __tablename__ = "photo_originals"
    __table_args__ = (
        CheckConstraint("orientation BETWEEN 1 AND 8", name="photo_originals_orientation"),
        CheckConstraint("analysed BETWEEN 0 AND 15", name="photo_originals_analysed"),
        Index("photo_originals_sha256", "sha256"),
    )

    photo_id: Mapped[str] = mapped_column(
        ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True
    )
    disc_id: Mapped[str | None] = mapped_column(
        ForeignKey("discs.id", ondelete="SET NULL"), default=None
    )
    path: Mapped[str] = mapped_column(String)  # as on the disc: never a path on this machine
    offset: Mapped[int | None] = mapped_column(Integer, default=None)  # where it begins on the disc
    sha256: Mapped[str] = mapped_column(String)  # of the bytes taken from the disc; not unique
    size: Mapped[int] = mapped_column(Integer)
    format: Mapped[str] = mapped_column(String)  # of the master; no CHECK: m37 adds video
    source_path: Mapped[str | None] = mapped_column(String, default=None)  # the kept BMP or GIF
    width: Mapped[int] = mapped_column(Integer)  # stored pixels, before the EXIF turn
    height: Mapped[int] = mapped_column(Integer)
    orientation: Mapped[int] = mapped_column(Integer, default=1)  # EXIF, 1-8
    taken_at: Mapped[str | None] = mapped_column(String, default=None)  # local, to the second
    file_date: Mapped[str | None] = mapped_column(String, default=None)  # YYYY-MM-DD
    camera: Mapped[str | None] = mapped_column(String, default=None)
    lat: Mapped[float | None] = mapped_column(Float, default=None)
    lon: Mapped[float | None] = mapped_column(Float, default=None)
    doubtful: Mapped[bool] = mapped_column(Boolean, default=False)  # the camera's clock was wrong
    hint_open: Mapped[bool] = mapped_column(Boolean, default=False)  # not applied or dismissed yet
    # the user has decided on the date (place): that the photo has none is no open question then
    date_settled: Mapped[bool] = mapped_column(Boolean, default=False)
    place_settled: Mapped[bool] = mapped_column(Boolean, default=False)
    carved: Mapped[bool] = mapped_column(Boolean, default=False)  # found without a file name
    bad: Mapped[list[list[int]]] = mapped_column(JSON, default=list)  # [file offset, length]
    damaged_bytes: Mapped[int] = mapped_column(Integer, default=0)
    # photo_analyse: 0 waiting, 1 being worked on, 2 done, 3 crashed; + 4 its faces were looked for
    # before, + 8 a run died on it once
    analysed: Mapped[int] = mapped_column(Integer, default=0)


class Video(Base):
    """What a photo with `media = 'video'` has besides (m37), 1:1 with it; its file, hash, dates
    and damage are in `photo_originals`."""

    __tablename__ = "videos"
    __table_args__ = (
        CheckConstraint("export_as IN ('mp4', 'mov', 'original')", name="videos_export_as"),
        CheckConstraint("scan IN ('waiting', 'running', 'done', 'failed')", name="videos_scan"),
    )

    photo_id: Mapped[str] = mapped_column(
        ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True
    )
    container: Mapped[str] = mapped_column(String)  # the demuxer name of `video_tools`
    video_codec: Mapped[str] = mapped_column(String)
    audio_codecs: Mapped[list[str]] = mapped_column(JSON)  # one per sound track
    # None until looked through
    duration_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    width: Mapped[int] = mapped_column(Integer)  # stored pixels, which need not be square
    height: Mapped[int] = mapped_column(Integer)
    interlaced: Mapped[bool] = mapped_column(Boolean)
    export_as: Mapped[str] = mapped_column(String)
    subtitles: Mapped[bool] = mapped_column(Boolean)
    scan: Mapped[str] = mapped_column(String, default="waiting")  # the video_scan job
    scan_faces: Mapped[bool] = mapped_column(Boolean)
    position_ms: Mapped[int] = mapped_column(Integer, default=0)  # looked through up to here
    # up when a slice starts, 0 when it ends: a slice that kills its process counts
    tries: Mapped[int] = mapped_column(Integer, default=0)
    scan_error: Mapped[str | None] = mapped_column(String, default=None)


class KnownFile(Base):
    """A disc file that needs no import any more (m36). Hashes only; survives cleanup and the
    disc's deletion."""

    __tablename__ = "known_files"
    __table_args__ = (CheckConstraint("why IN ('exported', 'deleted')", name="known_files_why"),)

    sha256: Mapped[str] = mapped_column(String, primary_key=True)
    why: Mapped[str] = mapped_column(String)
    at: Mapped[str] = mapped_column(String, default=now)


class Person(Base):
    __tablename__ = "people"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String)  # not unique: relatives can share a name
    note: Mapped[str | None] = mapped_column(Text, default=None)
    birth_year: Mapped[int | None] = mapped_column(Integer, default=None)
    birth_month: Mapped[int | None] = mapped_column(Integer, default=None)  # needs the year
    birth_day: Mapped[int | None] = mapped_column(Integer, default=None)  # needs the month
    created_at: Mapped[str] = mapped_column(String, default=now)


class FaceSample(Base):
    __tablename__ = "face_samples"
    __table_args__ = (
        CheckConstraint(
            "stage IN ('childhood', 'youth', 'adulthood', 'unknown')", name="face_samples_stage"
        ),
        Index("face_samples_person_id", "person_id"),
        Index("face_samples_source_photo_id", "source_photo_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    # deleting a person erases their samples first (05-compliance); SET NULL only guards a
    # person row removed some other way, so a sample is never left pointing at nothing
    person_id: Mapped[str | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"), default=None
    )
    stage: Mapped[str] = mapped_column(String, default="unknown")
    crop_path: Mapped[str] = mapped_column(String)
    source_photo_id: Mapped[str | None] = mapped_column(
        ForeignKey("photos.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[str] = mapped_column(String, default=now)


class FaceEmbedding(Base):
    __tablename__ = "face_embeddings"

    sample_id: Mapped[str] = mapped_column(
        ForeignKey("face_samples.id", ondelete="CASCADE"), primary_key=True
    )
    model_id: Mapped[str] = mapped_column(String, primary_key=True)  # no FK: models come and go
    vector: Mapped[bytes] = mapped_column(LargeBinary)  # float32


class PhotoFace(Base):
    __tablename__ = "photo_faces"
    __table_args__ = (
        Index("photo_faces_photo_id", "photo_id"),
        Index("photo_faces_sample_id", "sample_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    photo_id: Mapped[str] = mapped_column(ForeignKey("photos.id", ondelete="CASCADE"))
    box: Mapped[dict[str, Any]] = mapped_column(JSON)  # normalised x, y, w, h
    sample_id: Mapped[str] = mapped_column(ForeignKey("face_samples.id", ondelete="CASCADE"))
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    # an automatic, unconfirmed tag (m14): kept off the sample so it is never a recognition sample
    auto_person_id: Mapped[str | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"), default=None
    )
    # people the user said this face is not ("Not this person"): never guessed for it again
    rejected: Mapped[list[str] | None] = mapped_column(JSON, default=None)
    # in a video (m37): the frame `box` is in, and about how long the face is on screen
    at_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    seconds: Mapped[int | None] = mapped_column(Integer, default=None)


class ExportTarget(Base):
    __tablename__ = "export_targets"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('folder', 'smb', 'ftp', 'sftp', 'immich')", name="export_targets_kind"
        ),
        Index("export_targets_provisioned", "provisioned", unique=True),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    secret: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)  # encrypted, write-only
    # SFTP private key, encrypted and write-only; with one, `secret` is its passphrase
    private_key: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # `<ID>` of the IMMASCAN_TARGET_<ID> variable that declares it; the API cannot change it
    provisioned: Mapped[str | None] = mapped_column(String, default=None)


class Export(Base):
    __tablename__ = "exports"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="exports_status"),
        Index("exports_photo_id", "photo_id"),
        Index("exports_target_id", "target_id"),
        Index("exports_status", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    photo_id: Mapped[str] = mapped_column(ForeignKey("photos.id", ondelete="CASCADE"))
    target_id: Mapped[str] = mapped_column(ForeignKey("export_targets.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    remote_ref: Mapped[str | None] = mapped_column(String, default=None)
    size: Mapped[int | None] = mapped_column(Integer, default=None)  # of the file sent last
    # of the XMP beside it; 0: there was one, but its target was changed since
    sidecar: Mapped[int | None] = mapped_column(Integer, default=None)
    # the user's yes to an original that keeps what was taken back, for the next send only: the
    # digest of what the user saw (`exports._digest`)
    agreed: Mapped[str | None] = mapped_column(String, default=None)
    # fixed when the send is started; None: a video, or a row from before m41
    format: Mapped[str | None] = mapped_column(String, default=None)
    finished_at: Mapped[str | None] = mapped_column(String, default=None)


class ExportHash(Base):
    __tablename__ = "export_hashes"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    phash: Mapped[str] = mapped_column(String)
    dhash: Mapped[str] = mapped_column(String)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    embedding_model: Mapped[str | None] = mapped_column(String, default=None)
    exported_at: Mapped[str] = mapped_column(String, default=now)
    label: Mapped[str | None] = mapped_column(String, default=None)


class GeoPack(Base):
    __tablename__ = "geo_packs"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # e.g. TR, cities500
    downloaded_at: Mapped[str] = mapped_column(String, default=now)
    rows: Mapped[int] = mapped_column(Integer)


class GeoCoord(Base):
    """Indexed lat/lon side table for offline nearest-place lookup (FTS5 has no numeric index)."""

    __tablename__ = "geo_coords"
    __table_args__ = (Index("geo_coords_pack_lat_lon", "pack", "lat", "lon"),)

    pack: Mapped[str] = mapped_column(String, primary_key=True)
    geonameid: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    admin1: Mapped[str] = mapped_column(String)
    country: Mapped[str] = mapped_column(String)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    population: Mapped[int] = mapped_column(Integer)
    feature_class: Mapped[str | None] = mapped_column(String, default=None)  # NULL: pre-0013 pack


class TileRegion(Base):
    __tablename__ = "tile_regions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String)
    bbox: Mapped[list[float]] = mapped_column(JSON)
    path: Mapped[str] = mapped_column(String)
    bytes: Mapped[int] = mapped_column(Integer)
    downloaded_at: Mapped[str] = mapped_column(String, default=now)


class Model(Base):
    __tablename__ = "models"
    __table_args__ = (
        CheckConstraint("kind IN ('detect', 'embed', 'inpaint')", name="models_kind"),
        CheckConstraint("location IN ('builtin', 'runner')", name="models_location"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String)
    location: Mapped[str] = mapped_column(String)
    url: Mapped[str | None] = mapped_column(String, default=None)
    licence: Mapped[str | None] = mapped_column(String, default=None)
    healthy_at: Mapped[str | None] = mapped_column(String, default=None)


class OrientationLog(Base):
    """Debug log of the cut's orientation guesses (Settings > Debug, m32): numbers and ids only,
    no pixels or names. No foreign keys: a row outlives its photo. `final_rotation` NULL is
    pending; equal to `rotation` accepted, else corrected."""

    __tablename__ = "orientation_log"
    __table_args__ = (Index("orientation_log_photo_id", "photo_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    photo_id: Mapped[str] = mapped_column(String)
    scan_id: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, default=now)
    rotation: Mapped[int] = mapped_column(Integer)  # the guess
    unsure: Mapped[bool] = mapped_column(Boolean)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)  # the rest, flat: the export's columns
    final_rotation: Mapped[int | None] = mapped_column(Integer, default=None)
    settled_at: Mapped[str | None] = mapped_column(String, default=None)


class OcrLog(Base):
    """Debug log of the border-text reads (Settings > Debug, m33): one row per `photo_ocr` run,
    with the text read (photo content) but no pixels, file names or paths. No foreign keys: a row
    outlives its photo. `outcome`: pending (a date hint offered), applied or corrected (the user
    set the hint's date or another), dismissed, ignored (ready or exported with the hint left
    alone), no_text (no date found), failed, deleted (the photo went while it was read, or a new
    master replaced it while pending); a pending row whose photo is gone reads deleted."""

    __tablename__ = "ocr_log"
    __table_args__ = (Index("ocr_log_photo_id", "photo_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    photo_id: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, default=now)
    outcome: Mapped[str] = mapped_column(String)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)  # the rest, flat: the export's columns
    # the date the user last set on the photo (by the hint or by hand)
    final_precision: Mapped[str | None] = mapped_column(String, default=None)
    final_from: Mapped[str | None] = mapped_column(String, default=None)
    final_to: Mapped[str | None] = mapped_column(String, default=None)
    settled_at: Mapped[str | None] = mapped_column(String, default=None)


class Agent(Base):
    """A paired disc reader (m35): a computer, or the server's own sidecar (`builtin`). When it
    polled last and what its drives hold is only in memory (`agents.Live`)."""

    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String)
    host: Mapped[str] = mapped_column(String)
    key_hash: Mapped[str] = mapped_column(String, unique=True)  # sha256; the key itself is not kept
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, default=now)


class Disc(Base):
    """A CD or DVD seen in a drive (m35). Its image and sector map are files in data/discs/<id>/
    and what was read is only known from the map. `want` is what the user asked for; the agent
    `want_agent` follows it."""

    __tablename__ = "discs"
    __table_args__ = (
        CheckConstraint("media IN ('cd', 'dvd')", name="discs_media"),
        CheckConstraint("want IN ('read', 'retry')", name="discs_want"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    # sha256 of the TOC and volume hash; other discs with an equal one get ":2", ":3"
    identity: Mapped[str] = mapped_column(String, unique=True)
    label: Mapped[str | None] = mapped_column(String, default=None)
    media: Mapped[str] = mapped_column(String)
    info: Mapped[dict[str, Any]] = mapped_column(JSON)  # DiscInfo
    sector_bytes: Mapped[int] = mapped_column(Integer)
    sectors: Mapped[int] = mapped_column(Integer)
    want: Mapped[str | None] = mapped_column(String, default=None)
    # these two stay after a read: the drive it was last in
    want_agent: Mapped[str | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), default=None
    )
    want_drive: Mapped[str | None] = mapped_column(String, default=None)
    run: Mapped[str | None] = mapped_column(String, default=None)  # new for every read or retry
    last_error: Mapped[str | None] = mapped_column(String, default=None)
    last_read_at: Mapped[str | None] = mapped_column(String, default=None)  # when a read ended
    indexed_at: Mapped[str | None] = mapped_column(String, default=None)
    counts: Mapped[dict[str, int] | None] = mapped_column(JSON, default=None)  # of the index
    # codes of the indexer: why the file list may be incomplete
    warnings: Mapped[list[str] | None] = mapped_column(JSON, default=None)
    # the `import` object of GET /api/discs/{id}/photos (m36)
    import_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    created_at: Mapped[str] = mapped_column(String, default=now)


class DiscFile(Base):
    """One file of a disc's index: where its bytes lie in the image. Nothing is copied out."""

    __tablename__ = "disc_files"
    __table_args__ = (
        CheckConstraint("kind IN ('photo', 'video', 'other')", name="disc_files_kind"),
        Index("disc_files_disc_id_id", "disc_id", "id"),
        Index("disc_files_disc_id_sha256", "disc_id", "sha256"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    disc_id: Mapped[str] = mapped_column(ForeignKey("discs.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(String)  # as on the disc: never a path on this machine
    size: Mapped[int] = mapped_column(Integer)
    mtime: Mapped[str | None] = mapped_column(String, default=None)
    kind: Mapped[str] = mapped_column(String)
    # [image offset, length]; offset null: a hole, zeros that are not in the image
    extents: Mapped[list[list[int | None]]] = mapped_column(JSON)
    bad: Mapped[list[list[int]]] = mapped_column(JSON)  # [file offset, length]
    damaged_bytes: Mapped[int] = mapped_column(Integer, default=0)
    # path of the first file of the video this file belongs to (m37), its own for a single file;
    # None: a photo, another file, a DVD menu. An item's hash and import error are on its first row
    item: Mapped[str | None] = mapped_column(String, default=None)
    sha256: Mapped[str | None] = mapped_column(String, default=None)  # photos, videos; by disc_hash
    # trying (being decoded now), crashed, unreadable, too_large, too_large_lowmem, animated,
    # not_video
    import_error: Mapped[str | None] = mapped_column(String, default=None)
    # found in unlisted sectors, without a file name
    carved: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
