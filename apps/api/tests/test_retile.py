"""Masters cut before v0.8.0 are strip TIFFs: re-tiled once, same pixels (m25)."""

from pathlib import Path

import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import jobs, restore
from immascan_api.models import Job, Photo, Setting
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_photos import split_page
from test_restore import idle, row


def strip(path: Path) -> None:
    """Rewrite the master the way v0.7 cut it: deflate, not tiled."""
    tmp = path.with_suffix(".old.tif")
    pyvips.Image.new_from_file(str(path)).tiffsave(
        str(tmp), compression="deflate", predictor="horizontal"
    )
    tmp.replace(path)


def test_old_masters_are_retiled_once_with_the_same_pixels(
    app_client: TestClient, data_dir: Path
) -> None:
    first, second, *_ = split_page(app_client, data_dir)
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    paths = [data_dir / row(app_client, p.id).master_path for p in (first, second)]
    pixels = [pyvips.Image.new_from_file(str(p)).numpy() for p in paths]
    for p in paths:
        strip(p)
        assert "tile-width" not in pyvips.Image.new_from_file(str(p)).get_fields()
    with Session(engine) as s, s.begin():  # a re-cut of the first one's scan is running
        s.add(Job(kind="scan_crop", payload={"scan_id": first.scan_id}, status="running"))
    with Session(engine) as s:
        assert not restore.retile_master(s, data_dir, first.id)
    with Session(engine) as s, s.begin():
        s.query(Job).filter(Job.kind == "scan_crop").delete()
    with Session(engine) as s, s.begin():
        s.query(Setting).filter(Setting.key == "masters_tiled").delete()
    rendered = []
    for p in (first, second):  # as rendered from the strip master: under its key
        photo = row(app_client, p.id)
        old = data_dir / str(photo.render_path)
        rendered.append(old.with_name(f"{restore.version_key(data_dir, photo)}.jpg"))
        old.rename(rendered[-1])
        with Session(engine) as s, s.begin():
            s.get_one(type(photo), p.id).render_path = str(rendered[-1].relative_to(data_dir))
    jpegs = [r.read_bytes() for r in rendered]
    leftover = paths[0].with_name("master.crashed.part")
    leftover.write_bytes(b"debris")
    with Session(engine) as s:
        renders_before = s.query(Job).filter(Job.kind == "photo_render").count()
    restore.queue_retile(engine)  # photos exist and it has not run: queued
    idle(app_client)
    assert not leftover.exists()
    with Session(engine) as s:  # same pixels: the renders moved to the new keys, none redone
        assert s.query(Job).filter(Job.kind == "photo_render").count() == renders_before
    for p, old, jpeg in zip((first, second), rendered, jpegs, strict=True):
        photo = row(app_client, p.id)
        now = data_dir / str(photo.render_path)
        assert now != old and not old.exists() and now.read_bytes() == jpeg
        assert now.stem == restore.version_key(data_dir, photo)
    for p, before in zip(paths, pixels, strict=True):
        img = pyvips.Image.new_from_file(str(p))
        assert "tile-width" in img.get_fields()
        assert np.array_equal(img.numpy(), before)
    assert not list(paths[0].parent.glob("*.part"))
    with Session(engine) as s:
        assert s.get_one(Setting, "masters_tiled").value is True
        jobs = s.query(Job).filter(Job.kind == "masters_retile").count()
    restore.queue_retile(engine)  # done once: never again
    with Session(engine) as s:
        assert s.query(Job).filter(Job.kind == "masters_retile").count() == jobs == 1


def test_retile_reports_progress_per_photo(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    split_page(app_client, data_dir)
    idle(app_client)
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        n = s.query(Photo).filter(Photo.status.in_(("review", "ready"))).count()
    seen: list[float] = []
    monkeypatch.setattr(jobs, "report", lambda _p, f: seen.append(f) or True)
    restore.masters_retile({})
    assert n > 1 and seen == [i / n for i in range(1, n + 1)]


def test_a_new_data_dir_needs_no_retile(app_client: TestClient) -> None:
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        assert s.get_one(Setting, "masters_tiled").value is True
        assert s.query(Job).filter(Job.kind == "masters_retile").count() == 0
