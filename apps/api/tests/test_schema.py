import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import immascan_api.db
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from immascan_api import geo
from immascan_api.db import make_engine, migrate
from immascan_api.models import (
    Base,
    Export,
    ExportTarget,
    FaceEmbedding,
    FaceSample,
    Person,
    Photo,
    PhotoFace,
    Place,
    Scan,
)
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

TABLES = {
    "settings", "jobs", "scanners", "scans", "photos", "places", "people", "face_samples",
    "face_embeddings", "photo_faces", "export_targets", "exports", "export_hashes", "geo_packs",
    "geo_names", "tile_regions", "models", "albums",
}  # fmt: skip


def from_revision(first: str) -> Callable[[str, list[str]], list[str]]:
    """copytree ignore: bytecode and every migration numbered `first` or later."""
    return lambda _, names: [
        n for n in names if n == "__pycache__" or (n[:4].isdigit() and n[:4] >= first)
    ]


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    e = make_engine(tmp_path / "schema.db")
    migrate(e)
    yield e
    e.dispose()


def test_upgrade_creates_every_table(engine: Engine) -> None:
    assert set(inspect(engine).get_table_names()) >= TABLES


def test_models_match_migration(engine: Engine) -> None:
    def ours(name: object, type_: str, parent: object) -> bool:
        return not (type_ == "table" and str(name).startswith("geo_names"))  # FTS5 + shadows

    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"include_name": ours})
        assert compare_metadata(ctx, Base.metadata) == []


def photo(s: Session, **kw: object) -> Photo:
    scan = Scan(source="import", path="scans/a.tif", width=10, height=10)
    s.add(scan)
    s.flush()
    p = Photo(scan_id=scan.id, index=0, rect={}, master_path="photos/x/master.tif", **kw)
    s.add(p)
    s.flush()
    return p


def test_deleting_a_scan_removes_its_photos_and_their_faces_and_exports(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        p = photo(s)
        sample = FaceSample(crop_path="faces/a.png", source_photo_id=p.id)
        target = ExportTarget(kind="folder", name="t", config={})
        s.add_all([sample, target])
        s.flush()
        s.add_all([
            PhotoFace(photo_id=p.id, box={}, sample_id=sample.id),
            Export(photo_id=p.id, target_id=target.id),
        ])  # fmt: skip
        s.flush()
        s.execute(text("DELETE FROM scans"))
        for table in ("photos", "photo_faces", "exports"):
            assert s.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0
        # cleanup keeps the sample and its crop, only the link to the photo goes
        s.expire_all()
        assert sample.source_photo_id is None


def test_deleting_a_person_leaves_the_sample_unnamed(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        person = Person(name="A")
        s.add(person)
        s.flush()
        sample = FaceSample(person_id=person.id, crop_path="faces/a.png")
        s.add(sample)
        s.flush()
        s.execute(text("DELETE FROM people"))
        s.expire_all()
        assert sample.person_id is None


def test_deleting_a_place_keeps_the_photo(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        place = Place(name="P", lat=1.0, lon=2.0, source="map")
        s.add(place)
        s.flush()
        p = photo(s, place_id=place.id)
        s.execute(text("DELETE FROM places"))
        s.expire_all()
        assert p.place_id is None


def test_deleting_a_sample_removes_its_embeddings(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        sample = FaceSample(crop_path="faces/a.png")
        s.add(sample)
        s.flush()
        s.add(FaceEmbedding(sample_id=sample.id, model_id="m", vector=b"\0" * 8))
        s.flush()
        s.execute(text("DELETE FROM face_samples"))
        assert s.execute(text("SELECT count(*) FROM face_embeddings")).scalar() == 0


def test_dangling_reference_is_rejected(engine: Engine) -> None:
    with pytest.raises(IntegrityError), Session(engine) as s, s.begin():
        s.add(Photo(scan_id="nope", index=0, rect={}, master_path="x"))


def test_fts5_match(engine: Engine) -> None:
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO geo_names(name, ascii, alt_names, admin1, country, lat, lon, "
                "population, geonameid, pack) VALUES ('İstanbul', 'Istanbul', 'Constantinople', "
                "'Istanbul', 'TR', 41.0, 28.9, 15000000, 745044, 'TR')"
            )
        )
        row = c.execute(
            text("SELECT geonameid, lat FROM geo_names WHERE geo_names MATCH 'constantinople'")
        ).one()
    assert (row.geonameid, row.lat) == (745044, 41.0)
    with engine.begin() as c:  # one pack can be removed on its own
        c.execute(text("DELETE FROM geo_names WHERE pack = 'TR'"))
        assert c.execute(text("SELECT count(*) FROM geo_names")).scalar() == 0


def test_deleted_rows_are_overwritten_on_disk(tmp_path: Path) -> None:
    """secure_delete: an erased face vector must not linger in free pages or the WAL."""
    path = tmp_path / "x.db"
    engine = make_engine(path)
    marker = b"BIOMETRIC-VECTOR-MARKER" * 20
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA secure_delete").scalar() == 1
        c.exec_driver_sql("CREATE TABLE v (id INTEGER PRIMARY KEY, b BLOB)")
        c.exec_driver_sql("INSERT INTO v (b) VALUES (?)", (marker,))
        c.commit()
        c.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        assert marker in path.read_bytes()  # the check can see it while it is stored
        c.exec_driver_sql("DELETE FROM v")
        c.commit()
        c.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    engine.dispose()
    assert marker not in path.read_bytes()
    assert not any(marker in f.read_bytes() for f in tmp_path.glob("x.db-*"))


def test_0006_keeps_sane_scanners_and_their_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scanners the old auto-listing added stay; their SANE name becomes the device model."""
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations",
        tmp_path / "migrations",
        ignore=from_revision("0006"),
    )
    engine = make_engine(tmp_path / "old.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)  # up to 0005
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO scanners (id, name, kind, sane_device, tls_verify, created_at) "
                "VALUES ('s1', 'Acme Flatbed 1', 'sane', 'fake:usb:1', 1, 'now')"
            )
        )
    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    migrate(engine)
    with engine.connect() as c:
        row = c.execute(text("SELECT name, capabilities, presets FROM scanners")).one()
    assert row == ("Acme Flatbed 1", '{"make_model":"Acme Flatbed 1"}', None)
    engine.dispose()


def test_0007_rebuilds_tables_without_losing_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The batch rebuilds of scans, photos and photo_faces keep every row (foreign keys are off
    during migrations, so nothing cascades), and the photos land in the Default album."""
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations",
        tmp_path / "migrations",
        ignore=from_revision("0007"),
    )
    engine = make_engine(tmp_path / "old.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)  # up to 0006
    with Session(engine) as s, s.begin():
        s.execute(
            text(
                "INSERT INTO scans (id, source, path, width, height, status, created_at)"
                " VALUES ('s', 'import', 'a', 1, 1, 'split', 'now')"
            )
        )
        s.execute(
            text(
                'INSERT INTO photos (id, scan_id, "index", rect, master_path, rotation,'
                " orientation_unsure, deskew_deg, date_kind, status, created_at, updated_at)"
                " VALUES ('p', 's', 0, '{}', 'm', 0, 0, 0, 'year', 'review', 'n', 'n')"
            )
        )
        s.execute(
            text(
                "INSERT INTO face_samples (id, stage, crop_path, created_at)"
                " VALUES ('f', 'unknown', 'c', 'n')"
            )
        )
        s.execute(
            text(
                "INSERT INTO photo_faces (id, photo_id, box, sample_id, confirmed)"
                " VALUES ('b', 'p', '{}', 'f', 1)"
            )
        )
    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    migrate(engine)
    with engine.connect() as c:
        assert c.execute(text("SELECT album_id, date_kind, date_from_album FROM photos")).one() == (
            None, "year", 0,
        )  # fmt: skip
        assert c.execute(text("SELECT confirmed, auto_person_id FROM photo_faces")).one() == (
            1, None,
        )  # fmt: skip
        assert c.execute(text("SELECT count(*) FROM scans")).scalar() == 1
    engine.dispose()


def test_0009_backfills_geo_coords(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Upgrading from 0008 backfills `geo_coords` from existing `geo_names` rows so offline
    nearest-place lookups work without re-downloading packs."""
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations",
        tmp_path / "migrations",
        ignore=from_revision("0009"),
    )
    engine = make_engine(tmp_path / "old.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)  # up to 0008
    with engine.begin() as c:
        c.execute(text("INSERT INTO geo_packs(id, downloaded_at, rows) VALUES ('TR', 'now', 1)"))
        c.execute(
            text(
                "INSERT INTO geo_names(name, ascii, alt_names, admin1, country, lat, lon, "
                "population, geonameid, pack) VALUES ('Bursa', 'Bursa', '', 'Bursa', 'Turkey', "
                "40.18, 29.06, 1900000, 750269, 'TR')"
            )
        )
    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    migrate(engine)
    with Session(engine) as s:
        cols = {c["name"] for c in inspect(engine).get_columns("geo_coords")}
        assert {
            "pack",
            "geonameid",
            "name",
            "admin1",
            "country",
            "lat",
            "lon",
            "population",
        } <= cols
        assert "geo_rowid" not in cols
        assert s.execute(text("SELECT count(*) FROM geo_coords")).scalar() == 1
        hit = geo.nearest_local(s, 40.19, 29.06)
        assert hit is not None
        assert hit.name == "Bursa, Turkey"
    engine.dispose()
