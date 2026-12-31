import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import immascan_api.db
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from immascan_api import geo
from immascan_api.db import _alembic, make_engine, migrate
from immascan_api.models import (
    Base,
    Disc,
    Export,
    ExportTarget,
    FaceEmbedding,
    FaceSample,
    Person,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Place,
    Scan,
    Scanner,
    ScannerPath,
    Video,
)
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

TABLES = {
    "settings", "jobs", "scanners", "scanner_paths", "scans", "photos", "places", "people",
    "face_samples", "face_embeddings", "photo_faces", "export_targets", "exports", "export_hashes",
    "geo_packs", "geo_names", "tile_regions", "models", "albums", "orientation_log", "ocr_log",
    "agents", "discs", "disc_files", "photo_originals", "known_files", "videos",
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


def test_an_original_goes_with_its_photo_and_outlives_its_disc(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        disc = Disc(identity="i", media="cd", info={}, sector_bytes=2048, sectors=1)
        s.add(disc)
        s.flush()
        for n in range(2):
            s.add(
                Photo(
                    index=n,
                    rect={},
                    master_path="m",
                    original=PhotoOriginal(
                        disc_id=disc.id, path="A/1.JPG", sha256="0" * 64, size=1, format="jpeg",
                        width=2, height=1, orientation=6, bad=[],
                    ),
                )
            )  # fmt: skip
    with Session(engine) as s, s.begin():
        s.execute(text("DELETE FROM discs"))
    with Session(engine) as s, s.begin():
        first, second = s.scalars(select(Photo).order_by(Photo.index))
        assert first.scan_id is None and first.original is not None
        assert (first.original.disc_id, first.original.path) == (None, "A/1.JPG")
        s.delete(first)  # as cleanup does, with the original loaded
        s.flush()
        assert s.scalars(select(PhotoOriginal.photo_id)).all() == [second.id]
        s.execute(text("DELETE FROM photos"))
        assert s.execute(text("SELECT count(*) FROM photo_originals")).scalar() == 0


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
        row = c.execute(
            text(
                "SELECT s.name, p.capabilities, s.presets "
                "FROM scanners s JOIN scanner_paths p ON p.scanner_id = s.id"
            )
        ).one()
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


def test_deleting_a_scanner_removes_its_paths(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        scanner = Scanner(name="Flatbed")
        s.add(scanner)
        s.flush()
        s.add(
            ScannerPath(scanner_id=scanner.id, kind="escl_manual", url="https://scanner.test/eSCL")
        )
        s.flush()
        s.execute(text("DELETE FROM scanners"))
        assert s.execute(text("SELECT count(*) FROM scanner_paths")).scalar() == 0


def test_scanner_paths_partial_unique_indexes(engine: Engine) -> None:
    """Duplicate non-null url or sane_device is rejected, while multiple NULLs are allowed."""
    with Session(engine) as s, s.begin():
        s1, s2 = Scanner(name="A"), Scanner(name="B")
        s.add_all([s1, s2])
        s.flush()
        sid1 = s1.id
        s.add_all(
            [
                ScannerPath(scanner_id=sid1, kind="escl_manual", url="https://a.test/eSCL"),
                ScannerPath(scanner_id=s2.id, kind="escl_manual", url="https://b.test/eSCL"),
                ScannerPath(scanner_id=sid1, kind="sane", sane_device="fake:usb:1"),
                ScannerPath(scanner_id=s2.id, kind="sane", sane_device="fake:usb:2"),
            ]
        )
    with pytest.raises(IntegrityError), Session(engine) as s, s.begin():
        s.add(ScannerPath(scanner_id=sid1, kind="escl_manual", url="https://a.test/eSCL"))
    with pytest.raises(IntegrityError), Session(engine) as s, s.begin():
        s.add(ScannerPath(scanner_id=sid1, kind="sane", sane_device="fake:usb:1"))


def test_0010_merges_by_serial_keeps_top_ranked_presets_and_downgrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 1 & 2 on migration 0010:
    - An Epson Scan 2 USB row and an eSCL row sharing a serial merge into one scanner keeping
      the USB row's name and presets, both paths, and every reference (albums, scan jobs, scans).
    - Two same-model rows without serials stay two separate scanners.
    - Downgrade restores one row per path, and re-upgrade works cleanly."""
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations",
        tmp_path / "migrations",
        ignore=from_revision("0010"),
    )
    engine = make_engine(tmp_path / "old.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)  # up to 0009

    usb_dev = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    escl_caps = json.dumps(
        {
            "make_model": "EPSON L3350 Series",
            "serial": "X0TEST0001",
            "width": 2550,
            "height": 3510,
            "resolutions": [300, 600],
            "color_modes": ["RGB24"],
            "formats": ["image/jpeg"],
            "compression": [1, 3],
            "intents": ["Photo"],
        }
    )
    usb_presets = json.dumps({"dpi": 600, "mode": "color", "auto_colour": True})
    escl_presets = json.dumps({"dpi": 300, "mode": "gray", "auto_colour": False})

    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO scanners (id, name, kind, url, tls_verify, capabilities, presets, "
                "created_at) VALUES (:id, :name, 'escl_manual', :url, 0, :caps, :presets, 't1')"
            ),
            {
                "id": "s_escl",
                "name": "Living Room Wi-Fi",
                "url": "https://scanner.test/eSCL",
                "caps": escl_caps,
                "presets": escl_presets,
            },
        )
        c.execute(
            text(
                "INSERT INTO scanners (id, name, kind, sane_device, tls_verify, capabilities, "
                "presets, created_at) VALUES (:id, :name, 'sane', :dev, 1, :caps, :presets, 't2')"
            ),
            {
                "id": "s_usb",
                "name": "Desk USB",
                "dev": usb_dev,
                "caps": json.dumps({"make_model": "EPSON L3350 Series"}),
                "presets": usb_presets,
            },
        )
        for sid, dev, dpi in (("s_no1", "fake:usb:1", 300), ("s_no2", "fake:usb:2", 600)):
            c.execute(
                text(
                    "INSERT INTO scanners (id, name, kind, sane_device, tls_verify, capabilities, "
                    "presets, created_at) VALUES (:id, 'Acme Flatbed', 'sane', :dev, 1, :caps, "
                    ":presets, 't3')"
                ),
                {
                    "id": sid,
                    "dev": dev,
                    "caps": json.dumps({"make_model": "Acme Flatbed"}),
                    "presets": json.dumps({"dpi": dpi}),
                },
            )
        c.execute(
            text(
                "INSERT INTO albums (id, name, presets, date_kind, created_at) "
                "VALUES ('alb1', 'Family', :presets, 'none', 't1')"
            ),
            {"presets": json.dumps({"scanner_id": "s_escl", "dpi": 300})},
        )
        c.execute(
            text(
                "INSERT INTO scans (id, source, path, width, height, status, created_at) "
                "VALUES ('scan1', 'scan', 'scans/1.jpg', 40, 30, 'new', 't1')"
            )
        )
        c.execute(
            text(
                "INSERT INTO jobs (id, kind, payload, status, progress, created_at) "
                "VALUES ('job1', 'scan', :payload, 'done', 1.0, 't1')"
            ),
            {"payload": json.dumps({"scanner_id": "s_escl", "scan_id": "scan1", "dpi": 300})},
        )

    # up to 0017: 0018 offers no downgrade
    shutil.copytree(
        real.parent / "migrations", tmp_path / "to17" / "migrations", ignore=from_revision("0018")
    )
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "to17" / "db.py"))
    migrate(engine)

    with engine.connect() as c:
        scanners = c.execute(text("SELECT id, name, presets FROM scanners ORDER BY id")).all()
        assert [r.id for r in scanners] == ["s_no1", "s_no2", "s_usb"]
        merged = next(r for r in scanners if r.id == "s_usb")
        assert merged.name == "Desk USB"
        assert json.loads(merged.presets) == {"dpi": 600, "mode": "color", "auto_colour": True}

        paths = c.execute(
            text(
                "SELECT scanner_id, kind, sane_device, url, tls_verify, serial "
                "FROM scanner_paths ORDER BY scanner_id, kind DESC"
            )
        ).all()
        usb_paths = [p for p in paths if p.scanner_id == "s_usb"]
        assert len(usb_paths) == 2
        assert {(p.kind, p.sane_device, p.url, p.tls_verify, p.serial) for p in usb_paths} == {
            ("sane", usb_dev, None, 1, "X0TEST0001"),
            ("escl_manual", None, "https://scanner.test/eSCL", 0, "X0TEST0001"),
        }
        # no-serial twins stay separate with one path each
        assert [p.serial for p in paths if p.scanner_id in ("s_no1", "s_no2")] == [None, None]
        # references to the merged-away scanner id moved to s_usb; scan stays intact
        alb_presets = json.loads(
            c.execute(text("SELECT presets FROM albums WHERE id = 'alb1'")).scalar_one()
        )
        assert alb_presets["scanner_id"] == "s_usb"
        job_payload = json.loads(
            c.execute(text("SELECT payload FROM jobs WHERE id = 'job1'")).scalar_one()
        )
        assert job_payload["scanner_id"] == "s_usb" and job_payload["scan_id"] == "scan1"
        assert c.execute(text("SELECT count(*) FROM scans WHERE id = 'scan1'")).scalar() == 1

    # Downgrade to 0009: restores one scanner row per path
    cfg = _alembic()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            conn.exec_driver_sql("BEGIN")
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0009")
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
            conn.exec_driver_sql("COMMIT")
        finally:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")

    assert "scanner_paths" not in inspect(engine).get_table_names()
    with engine.connect() as c:
        restored = c.execute(
            text("SELECT id, name, kind, sane_device, url, tls_verify, presets FROM scanners")
        ).all()
        assert len(restored) == 4  # one row per path
        usb_row = next(r for r in restored if r.sane_device == usb_dev)
        escl_row = next(r for r in restored if r.url == "https://scanner.test/eSCL")
        assert usb_row.id == "s_usb"
        assert escl_row.id != "s_usb" and escl_row.tls_verify == 0
        assert json.loads(usb_row.presets) == {"dpi": 600, "mode": "color", "auto_colour": True}

    # Re-upgrade back to 0010 merges cleanly again
    migrate(engine)
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM scanners")).scalar() == 3
        assert c.execute(text("SELECT count(*) FROM scanner_paths")).scalar() == 4
    engine.dispose()


def test_0010_deduplicates_legacy_rows_sharing_sane_device_or_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy `scanners` had no uniqueness on `sane_device` or `url`: duplicate rows fold into the
    first row (keeping its name and presets), leave one path, and repoint albums and scan jobs."""
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations",
        tmp_path / "migrations",
        ignore=from_revision("0010"),
    )
    engine = make_engine(tmp_path / "dup.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)  # up to 0009

    with engine.begin() as c:
        for sid, name, dpi in (("s_dev1", "USB First", 600), ("s_dev2", "USB Dup", 300)):
            c.execute(
                text(
                    "INSERT INTO scanners (id, name, kind, sane_device, tls_verify, capabilities, "
                    "presets, created_at) VALUES (:id, :name, 'sane', 'fake:usb:1', 1, :caps, "
                    ":presets, 't1')"
                ),
                {
                    "id": sid,
                    "name": name,
                    "caps": json.dumps({"make_model": "Acme Flatbed"}),
                    "presets": json.dumps({"dpi": dpi}),
                },
            )
        for sid, name, dpi in (("s_url1", "Wi-Fi First", 600), ("s_url2", "Wi-Fi Dup", 300)):
            c.execute(
                text(
                    "INSERT INTO scanners (id, name, kind, url, tls_verify, capabilities, "
                    "presets, created_at) VALUES (:id, :name, 'escl_manual', "
                    "'https://scanner.test/eSCL', 1, :caps, :presets, 't1')"
                ),
                {
                    "id": sid,
                    "name": name,
                    "caps": json.dumps({"make_model": "Acme Wi-Fi", "resolutions": [300, 600]}),
                    "presets": json.dumps({"dpi": dpi}),
                },
            )
        for alb_id, sid in (("alb_dev", "s_dev2"), ("alb_url", "s_url2")):
            c.execute(
                text(
                    "INSERT INTO albums (id, name, presets, date_kind, created_at) "
                    "VALUES (:id, :id, :presets, 'none', 't1')"
                ),
                {"id": alb_id, "presets": json.dumps({"scanner_id": sid})},
            )
        for job_id, sid in (("job_dev", "s_dev2"), ("job_url", "s_url2")):
            c.execute(
                text(
                    "INSERT INTO jobs (id, kind, payload, status, progress, created_at) "
                    "VALUES (:id, 'scan', :payload, 'done', 1.0, 't1')"
                ),
                {"id": job_id, "payload": json.dumps({"scanner_id": sid, "dpi": 300})},
            )

    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    migrate(engine)  # upgrade to 0010 without UNIQUE constraint failure

    with engine.connect() as c:
        scanners = c.execute(text("SELECT id, name, presets FROM scanners ORDER BY id")).all()
        assert [(r.id, r.name, json.loads(r.presets)) for r in scanners] == [
            ("s_dev1", "USB First", {"dpi": 600}),
            ("s_url1", "Wi-Fi First", {"dpi": 600}),
        ]
        paths = c.execute(
            text("SELECT scanner_id, kind, sane_device, url FROM scanner_paths ORDER BY scanner_id")
        ).all()
        assert [(p.scanner_id, p.kind, p.sane_device, p.url) for p in paths] == [
            ("s_dev1", "sane", "fake:usb:1", None),
            ("s_url1", "escl_manual", None, "https://scanner.test/eSCL"),
        ]
        assert (
            json.loads(
                c.execute(text("SELECT presets FROM albums WHERE id = 'alb_dev'")).scalar_one()
            )["scanner_id"]
            == "s_dev1"
        )
        assert (
            json.loads(
                c.execute(text("SELECT presets FROM albums WHERE id = 'alb_url'")).scalar_one()
            )["scanner_id"]
            == "s_url1"
        )
        assert (
            json.loads(
                c.execute(text("SELECT payload FROM jobs WHERE id = 'job_dev'")).scalar_one()
            )["scanner_id"]
            == "s_dev1"
        )
        assert (
            json.loads(
                c.execute(text("SELECT payload FROM jobs WHERE id = 'job_url'")).scalar_one()
            )["scanner_id"]
            == "s_url1"
        )
    engine.dispose()


def test_0018_keeps_rows_and_constraints_and_has_no_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The batch rebuild of photos (scan_id becomes nullable) loses no row and no constraint."""
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations", tmp_path / "migrations", ignore=from_revision("0018")
    )
    engine = make_engine(tmp_path / "old.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)  # up to 0017

    def shape() -> dict[str, object]:
        insp = inspect(engine)
        return {
            "columns": {
                c["name"]: {**c, "type": str(c["type"])} for c in insp.get_columns("photos")
            },
            "pk": insp.get_pk_constraint("photos"),
            "checks": sorted(insp.get_check_constraints("photos"), key=lambda c: str(c["name"])),
            "fks": sorted(insp.get_foreign_keys("photos"), key=lambda f: f["constrained_columns"]),
            "indexes": sorted(insp.get_indexes("photos"), key=lambda i: str(i["name"])),
        }

    before = shape()
    assert len(before["checks"]) == 3 and len(before["fks"]) == 3  # type: ignore[arg-type]
    with engine.begin() as c:
        for sql in (
            "INSERT INTO scans (id, source, path, width, height, status, created_at)"
            " VALUES ('s', 'import', 'a', 1, 1, 'split', 'n')",
            'INSERT INTO photos (id, scan_id, "index", rect, master_path, rotation,'
            " orientation_unsure, deskew_deg, date_kind, status, created_at, updated_at)"
            " VALUES ('p', 's', 0, '{}', 'm', 90, 0, 0, 'year', 'review', 'n', 'n')",
            "INSERT INTO face_samples (id, stage, crop_path, source_photo_id, created_at)"
            " VALUES ('f', 'unknown', 'c', 'p', 'n')",
            "INSERT INTO photo_faces (id, photo_id, box, sample_id, confirmed)"
            " VALUES ('b', 'p', '{}', 'f', 1)",
            "INSERT INTO export_targets (id, kind, name, config) VALUES ('t', 'folder', 't', '{}')",
            "INSERT INTO exports (id, photo_id, target_id, status, attempts)"
            " VALUES ('e', 'p', 't', 'done', 1)",
            *(
                "INSERT INTO discs (id, identity, media, info, sector_bytes, sectors, counts,"
                f" created_at) VALUES ('{d}', '{d}', 'cd', '{{}}', 2048, 9, '{counts}', 'n')"
                for d, counts in (("d", '{"photo": 3, "damaged": 2}'), ("new", "null"))
            ),
            *(
                "INSERT INTO disc_files (id, disc_id, path, size, kind, extents, bad,"
                " damaged_bytes)"
                f" VALUES ('{size}{bad}', 'd', 'x', {size}, 'other', '[]', '[]', {bad})"
                for size, bad in ((9, 9), (9, 1), (0, 0))
            ),
        ):
            c.execute(text(sql))
    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    migrate(engine)

    before["columns"]["scan_id"]["nullable"] = True  # type: ignore[index]
    after = shape()
    after["columns"].pop("media")  # type: ignore[attr-defined]  # 0019
    after["checks"] = [c for c in after["checks"] if c["name"] != "photos_media"]  # type: ignore[attr-defined]
    assert after == before
    with Session(engine) as s:
        photo = s.scalars(select(Photo)).one()
        assert (photo.id, photo.scan_id, photo.rotation, photo.original) == ("p", "s", 90, None)
        assert s.scalars(select(PhotoFace.photo_id)).all() == ["p"]
        assert s.scalars(select(FaceSample.source_photo_id)).all() == ["p"]
        assert s.scalars(select(Export.photo_id)).all() == ["p"]
        counts = {d.id: d.counts for d in s.scalars(select(Disc))}
        # 0019 counts the last two anew
        assert counts == {
            "d": {"photo": 3, "damaged": 2, "lost": 1, "video": 0, "other": 3}, "new": None
        }  # fmt: skip
    cfg = _alembic()
    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        with pytest.raises(NotImplementedError):
            command.downgrade(cfg, "0017")
    engine.dispose()


def test_0019_keeps_rows_and_makes_every_photo_a_photo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scan photos, disc photos, faces and exports outlive the batch rebuild of photos."""
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations", tmp_path / "migrations", ignore=from_revision("0019")
    )
    engine = make_engine(tmp_path / "old.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)  # up to 0018
    photo = (
        'INSERT INTO photos (id, scan_id, "index", rect, master_path, rotation,'
        " orientation_unsure, deskew_deg, date_kind, status, created_at, updated_at)"
        " VALUES ('{}', {}, 0, '{{}}', 'm', 90, 0, 0, 'year', 'review', 'n', 'n')"
    )
    with engine.begin() as c:
        for sql in (
            "INSERT INTO scans (id, source, path, width, height, status, created_at)"
            " VALUES ('s', 'import', 'a', 1, 1, 'split', 'n')",
            photo.format("p", "'s'"),
            photo.format("d", "NULL"),
            "INSERT INTO discs (id, identity, media, info, sector_bytes, sectors, created_at)"
            " VALUES ('c', 'i', 'cd', '{}', 2048, 1, 'n')",
            "INSERT INTO disc_files (id, disc_id, path, size, kind, extents, bad, damaged_bytes)"
            " VALUES ('x', 'c', 'A.JPG', 1, 'photo', '[]', '[]', 0)",
            "INSERT INTO photo_originals (photo_id, disc_id, path, sha256, size, format, width,"
            " height, orientation, doubtful, hint_open, date_settled, place_settled, carved, bad,"
            " damaged_bytes, analysed)"
            " VALUES ('d', 'c', 'A.JPG', 'h', 1, 'jpeg', 1, 1, 1, 0, 0, 1, 1, 0, '[]', 0, 2)",
            "INSERT INTO face_samples (id, stage, crop_path, source_photo_id, created_at)"
            " VALUES ('f', 'unknown', 'c', 'p', 'n')",
            "INSERT INTO face_embeddings (sample_id, model_id, vector) VALUES ('f', 'm', x'00')",
            "INSERT INTO photo_faces (id, photo_id, box, sample_id, confirmed)"
            " VALUES ('b', 'p', '{}', 'f', 1)",
            "INSERT INTO export_targets (id, kind, name, config) VALUES ('t', 'folder', 't', '{}')",
            "INSERT INTO exports (id, photo_id, target_id, status, attempts)"
            " VALUES ('e', 'd', 't', 'done', 1)",
        ):
            c.execute(text(sql))

    def rows() -> dict[str, list[dict[str, object]]]:
        with engine.connect() as c:
            names = [n for n in inspect(engine).get_table_names() if not n.startswith("geo_")]
            return {
                n: [dict(r) for r in c.execute(text(f"SELECT * FROM {n}")).mappings()]
                for n in names
                if n != "alembic_version"
            }

    before = rows()
    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    migrate(engine)

    after = rows()
    assert after.pop("videos") == []
    for row in before["photos"]:
        row["media"] = "photo"
    before["photo_faces"][0] |= {"at_ms": None, "seconds": None}
    before["disc_files"][0]["item"] = None
    before["exports"][0] |= {"sidecar": None, "agreed": None, "format": None}  # 0020, 0021
    before["scans"][0] |= {"export_format": None, "path_label": None, "fallback_from": None}  # 0021
    assert after == before
    with Session(engine) as s:
        assert [p.video for p in s.scalars(select(Photo))] == [None, None]
    engine.dispose()


def video(photo_id: str, **kw: object) -> Video:
    fields: dict[str, object] = {
        "container": "avi", "video_codec": "mpeg4", "audio_codecs": ["mp3"], "width": 720,
        "height": 576, "interlaced": False, "export_as": "mp4", "subtitles": False,
        "scan_faces": True,
    }  # fmt: skip
    return Video(photo_id=photo_id, **fields | kw)


def test_a_video_goes_with_its_photo(engine: Engine) -> None:
    with Session(engine) as s:
        p = photo(s, media="video")
        p.video = video(p.id)
        s.commit()
        pid = p.id
        assert (p.video.scan, p.video.position_ms, p.video.tries) == ("waiting", 0, 0)
        s.delete(p)
        s.commit()
        assert s.get(Video, pid) is None
        other = photo(s, media="video")
        other.video = video(other.id)
        s.commit()
    with engine.begin() as c:  # and by the foreign key alone
        c.execute(text("DELETE FROM photos"))
        assert c.execute(text("SELECT count(*) FROM videos")).scalar() == 0


def test_video_checks_refuse_other_values(engine: Engine) -> None:
    with Session(engine) as s:
        with pytest.raises(IntegrityError, match="photos_media"):
            photo(s, media="audio")
        s.rollback()
        for name, bad in (
            ("videos_export_as", {"export_as": "mkv"}),
            ("videos_scan", {"scan": "x"}),
        ):
            p = photo(s, media="video")
            p.video = video(p.id, **bad)
            with pytest.raises(IntegrityError, match=name):
                s.flush()
            s.rollback()
