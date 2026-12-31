import asyncio
import contextlib
import errno
import io
import os
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from immascan_api import cleanup, disc_store, downloads, jobs, lowmem
from immascan_api.models import (
    Album,
    Export,
    ExportHash,
    FaceSample,
    Job,
    JobStatus,
    KnownFile,
    Person,
    Photo,
    PhotoFace,
    Scan,
)
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_export import add_photo


@pytest.fixture(autouse=True)
def hold_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests run the jobs themselves; the dispatcher must not race them."""
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)


def db(client: TestClient) -> Session:
    return Session(client.app.state.engine)  # type: ignore[attr-defined]


def post(client: TestClient, ids: list[str], **options: object) -> Any:
    return client.post("/api/downloads", json={"photo_ids": ids, "options": options})


def run(client: TestClient, job_id: str) -> str | None:
    """One run of the handler, and what the dispatcher does with its result; the error code."""
    with db(client) as s, s.begin():  # as claimed: `remember` writes to its row
        job = s.get_one(Job, job_id)
        job.status, job.owner = JobStatus.RUNNING, "me"
        payload = job.payload | {"_job": [job_id, "me"]}
    error = None
    try:
        downloads.run_download(payload)
    except jobs.Again:
        with db(client) as s, s.begin():
            s.get_one(Job, job_id).status = JobStatus.QUEUED
        return "again"
    except jobs.JobError as e:
        error = str(e)
    with db(client) as s, s.begin():
        job = s.get_one(Job, job_id)
        job.status, job.error = JobStatus.FAILED if error else JobStatus.DONE, error
        if error:
            downloads._remove(s, job.payload)
    return error


def download(client: TestClient, ids: list[str], **options: object) -> str:
    r = post(client, ids, **options)
    assert r.status_code == 202, r.text
    job_id = str(r.json()["job_id"])
    run(client, job_id)
    return job_id


def state(client: TestClient, job_id: str) -> dict[str, Any]:
    r = client.get(f"/api/downloads/{job_id}")
    assert r.status_code == 200, r.text
    return dict(r.json())


def names_in_zip(client: TestClient, job_id: str) -> list[str]:
    r = client.get(f"/api/downloads/{job_id}/file")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip", r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.testzip() is None
        assert {i.compress_type for i in z.infolist()} == {zipfile.ZIP_STORED}
        return z.namelist()


def folder(data: Path, job_id: str) -> Path:
    return data / "downloads" / job_id


def never_exported(client: TestClient, ids: list[str]) -> None:
    with db(client) as s:
        for pid in ids:
            photo = s.get_one(Photo, pid)
            assert photo.status == "ready" and photo.exported_at is None
        for table in (Export, ExportHash, KnownFile):
            assert s.scalars(select(table)).first() is None


def test_one_photo_is_the_file_itself(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    job = download(app_client, [pid])
    got = state(app_client, job)
    assert (got["status"], got["ready"], got["count"], got["failed"]) == ("done", True, 1, [])
    assert got["name"] == "1975-06-01_Izmir_Konak_001.jpg"
    r = app_client.get(f"/api/downloads/{job}/file")
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"
    assert len(r.content) == got["size"] == int(r.headers["content-length"])
    assert r.headers["content-disposition"].startswith(f'attachment; filename="{got["name"]}"')
    assert r.headers["x-content-type-options"] == "nosniff"
    assert os.listdir(folder(data_dir, job)) == [got["name"]]  # no temporary files left
    never_exported(app_client, [pid])


def test_two_scans_with_equal_names_in_one_zip(app_client: TestClient, data_dir: Path) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(2)]
    job = download(app_client, ids)
    assert names_in_zip(app_client, job) == [
        "1975-06-01_Izmir_Konak_001.jpg",
        "1975-06-01_Izmir_Konak_001 (2).jpg",
    ]
    got = state(app_client, job)
    assert got["count"] == 2 and got["name"].startswith("immascan-") and got["name"][-4:] == ".zip"
    never_exported(app_client, ids)


def test_format_of_the_album_the_scan_and_the_request(
    app_client: TestClient, data_dir: Path
) -> None:
    by_album, by_scan = (add_photo(app_client, data_dir) for _ in range(2))
    with db(app_client) as s, s.begin():
        album = Album(name="a", presets={"export_format": "png"})
        s.add(album)
        s.flush()
        for pid in (by_album, by_scan):
            s.get_one(Photo, pid).album_id = album.id
        s.get_one(Scan, s.get_one(Photo, by_scan).scan_id).export_format = "tiff"
    job = download(app_client, [by_album, by_scan])
    assert [Path(n).suffix for n in names_in_zip(app_client, job)] == [".png", ".tif"]
    job = download(app_client, [by_album, by_scan], format="jpeg")
    assert [Path(n).suffix for n in names_in_zip(app_client, job)] == [".jpg", ".jpg"]


def test_the_master_comes_along(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    stored = (data_dir / "r" / "m.tif").read_bytes()
    job = download(app_client, [pid], include_master=True)
    assert names_in_zip(app_client, job) == [
        "1975-06-01_Izmir_Konak_001.jpg",
        "1975-06-01_Izmir_Konak_001-master.tif",
    ]
    assert (data_dir / "r" / "m.tif").read_bytes() == stored


def test_strip_faces_takes_the_name_out(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    with db(app_client) as s, s.begin():
        person = Person(name="Deneme Kisi")
        s.add(person)
        s.flush()
        box = {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5}
        sample = FaceSample(person_id=person.id, crop_path="c.jpg")
        s.add(sample)
        s.flush()
        s.add(PhotoFace(photo_id=pid, sample_id=sample.id, box=box))
    for strip in (False, True):
        job = download(app_client, [pid], strip_faces=strip)
        content = app_client.get(f"/api/downloads/{job}/file").content
        assert (b"Deneme Kisi" in content) is not strip


def test_what_is_refused(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    assert post(app_client, []).status_code == 422
    assert post(app_client, [f"x{i}" for i in range(51)]).status_code == 422
    assert post(app_client, [pid, pid]).status_code == 422
    video = add_photo(app_client, data_dir, media="video")
    r = post(app_client, [pid, video])
    assert (r.status_code, r.json()["detail"]) == (422, "video_not_downloadable")
    with db(app_client) as s, s.begin():
        s.get_one(Photo, pid).status = "review"
    r = post(app_client, [pid])
    assert (r.status_code, r.json()["detail"]) == (409, "photo_not_ready")
    with db(app_client) as s:
        assert s.scalars(select(Job).where(Job.kind == downloads.KIND)).first() is None


def test_needs_a_session(anon_client: TestClient) -> None:
    anon_client.headers.update({"X-ImmaScan": "1"})
    assert post(anon_client, ["x"]).status_code == 401
    assert anon_client.get("/api/downloads/x").status_code == 401
    assert anon_client.get("/api/downloads/x/file").status_code == 401


def test_other_job_not_ready_and_gone(app_client: TestClient, data_dir: Path) -> None:
    with db(app_client) as s, s.begin():
        s.add(Job(id="other", kind="noop", payload={}))
    for job_id in ("other", "missing"):
        for url in (f"/api/downloads/{job_id}", f"/api/downloads/{job_id}/file"):
            r = app_client.get(url)
            assert (r.status_code, r.json()["detail"]) == (404, "job_not_found")
    ids = [add_photo(app_client, data_dir) for _ in range(2)]
    job = str(post(app_client, ids).json()["job_id"])
    got = state(app_client, job)
    assert (got["ready"], got["count"], got["size"], got["name"]) == (False, None, None, None)
    r = app_client.get(f"/api/downloads/{job}/file")
    assert (r.status_code, r.json()["detail"]) == (409, "download_not_ready")
    run(app_client, job)
    next(folder(data_dir, job).iterdir()).unlink()
    assert state(app_client, job)["ready"] is False
    r = app_client.get(f"/api/downloads/{job}/file")
    assert (r.status_code, r.json()["detail"]) == (410, "download_gone")


def test_a_file_swept_during_the_zip_breaks_it(app_client: TestClient, data_dir: Path) -> None:
    job = download(app_client, [add_photo(app_client, data_dir) for _ in range(2)])
    with db(app_client) as s:
        files = downloads._files(s.get_one(Job, job))
    assert files is not None
    stream = downloads._zip(files)
    got = next(stream)
    shutil.rmtree(folder(data_dir, job))
    with pytest.raises(FileNotFoundError):
        for block in stream:
            got += block
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(io.BytesIO(got))


def break_photo(client: TestClient, pid: str) -> None:
    with db(client) as s, s.begin():
        photo = s.get_one(Photo, pid)
        photo.render_path = photo.master_path = "r/missing.jpg"


def test_one_photo_fails_the_others_come(app_client: TestClient, data_dir: Path) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(3)]
    job = str(post(app_client, ids, include_master=True).json()["job_id"])
    with db(app_client) as s, s.begin():
        s.delete(s.get_one(Photo, ids[0]))
        s.get_one(Photo, ids[1]).master_path = "r/missing.tif"  # its own file works, not this
    assert run(app_client, job) is None
    got = state(app_client, job)
    assert got["failed"] == [
        {"photo_id": ids[0], "error": "photo_gone"},
        {"photo_id": ids[1], "error": "metadata_failed"},  # the master: exiftool cannot read it
    ]
    assert got["count"] == len(os.listdir(folder(data_dir, job))) == 2  # ids[2] and its master


def test_a_missing_master_fails_its_photo_only(app_client: TestClient, data_dir: Path) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(2)]
    with db(app_client) as s, s.begin():
        photo = s.get_one(Photo, ids[0])  # to be rendered: `imaging` raises a JobError of its own
        photo.render_path, photo.master_path = None, "r/missing.tif"
    job = download(app_client, ids)
    got = state(app_client, job)
    assert (got["status"], got["count"]) == ("done", 1)
    assert got["failed"] == [{"photo_id": ids[0], "error": "render_failed"}]


def test_all_fail(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    break_photo(app_client, pid)
    job = download(app_client, [pid])
    got = state(app_client, job)
    assert (got["status"], got["error"], got["ready"]) == ("failed", "download_failed", False)
    assert got["failed"] == [{"photo_id": pid, "error": "render_failed"}]
    assert not folder(data_dir, job).exists()


@pytest.mark.parametrize("before", [True, False])
def test_disk_full(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, before: bool
) -> None:
    pid = add_photo(app_client, data_dir)
    job = str(post(app_client, [pid]).json()["job_id"])
    if before:
        monkeypatch.setattr(disc_store, "free", lambda data: 0)
    else:

        def full(*a: object) -> None:
            raise OSError(errno.ENOSPC, "full")

        monkeypatch.setattr(downloads, "picture_file", full)
    assert run(app_client, job) == "disk_full"
    assert not folder(data_dir, job).exists()


def test_slices_resume_without_duplicates(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(3)]
    job = str(post(app_client, ids).json()["job_id"])
    monkeypatch.setattr(downloads, "SLICE_SECONDS", 0.0)
    assert run(app_client, job) == "again"
    with db(app_client) as s:
        kept = s.get_one(Job, job).payload
    assert kept["next"] == 1 and len(kept["files"]) == 1
    # a crash after the second file's rename, before it was remembered
    left = folder(data_dir, job) / "1975-06-01_Izmir_Konak_001 (2).jpg"  # the next one's name
    left.write_bytes(b"left over")
    assert [run(app_client, job), run(app_client, job)] == ["again", None]
    names = names_in_zip(app_client, job)
    assert len(names) == len(set(names)) == 3 and left.name in names
    assert left.read_bytes()[:2] == b"\xff\xd8"
    assert state(app_client, job)["count"] == 3


def test_retry_starts_from_nothing(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    break_photo(app_client, pid)
    job = download(app_client, [pid])
    folder(data_dir, job).mkdir(parents=True)  # as if the failure had left it
    assert app_client.post(f"/api/jobs/{job}/retry").status_code == 202
    assert not folder(data_dir, job).exists()
    with db(app_client) as s, s.begin():
        payload = s.get_one(Job, job).payload
        assert (payload["next"], payload["files"], payload["failed"]) == (0, [], [])
        photo = s.get_one(Photo, pid)
        photo.render_path, photo.master_path = "r/p.jpg", "r/m.tif"
    assert run(app_client, job) is None
    assert state(app_client, job)["count"] == 1


def test_sweep_keeps_the_young_and_the_open(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    young, old = (download(app_client, [pid]) for _ in range(2))
    queued, running = (str(post(app_client, [pid]).json()["job_id"]) for _ in range(2))
    with db(app_client) as s, s.begin():
        s.get_one(Job, running).status = JobStatus.RUNNING
    past = time.time() - downloads.KEEP_SECONDS - 60
    for name in (old, queued, running, "no-job"):
        folder(data_dir, name).mkdir(exist_ok=True)
        os.utime(folder(data_dir, name), (past, past))
    downloads.sweep_all()
    assert sorted(os.listdir(data_dir / "downloads")) == sorted([young, queued, running])


def test_nothing_is_hashed(app_client: TestClient, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    with db(app_client) as s, s.begin():
        photo = s.get_one(Photo, pid)
        photo.phash = photo.dhash = None
    download(app_client, [pid])
    with db(app_client) as s:
        photo = s.get_one(Photo, pid)
        assert (photo.phash, photo.dhash, photo.embedding) == (None, None, None)


def test_synced_before_the_rename_and_before_it_is_remembered(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = str(
        post(app_client, [add_photo(app_client, data_dir)], include_master=True).json()["job_id"]
    )
    seen: list[tuple[str, list[str]]] = []  # what was synced, and the names in the folder then
    real_sync, real_remember = disc_store.sync, jobs.remember

    def names() -> list[str]:
        return sorted(p.suffix for p in folder(data_dir, job).iterdir() if p.is_file())

    def sync(path: Path) -> None:
        seen.append(("folder" if path.is_dir() else path.suffix, names()))
        real_sync(path)

    def remember(*args: Any, **kw: Any) -> None:
        seen.append(("remember", names()))
        real_remember(*args, **kw)

    monkeypatch.setattr(disc_store, "sync", sync)
    monkeypatch.setattr(jobs, "remember", remember)
    assert run(app_client, job) is None
    assert seen == [
        (".jpg", []),
        (".tif", []),
        ("folder", [".jpg", ".tif"]),
        ("remember", [".jpg", ".tif"]),
    ]


def test_a_disk_that_fills_during_a_render(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = str(post(app_client, [add_photo(app_client, data_dir)]).json()["job_id"])

    def fails(db: Session, data: Path, photo: Photo, *a: Any) -> None:
        tmp: Path = a[-1]
        (tmp / "big").write_bytes(b"x")
        # as a real disk: full as long as the temporary file is there
        monkeypatch.setattr(disc_store, "free", lambda d: 0 if (tmp / "big").exists() else 1 << 40)
        raise RuntimeError("libvips says no")

    monkeypatch.setattr(downloads, "picture_file", fails)
    assert run(app_client, job) == "disk_full"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (OSError(errno.EDQUOT, "/secret/path"), "disk_full"),
        (OperationalError("x", {}, Exception("database or disk is full")), "disk_full"),
        (RuntimeError("/secret/path"), "download_failed"),
    ],
)
def test_no_exception_text_reaches_the_job(
    app_client: TestClient,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    code: str,
) -> None:
    job = str(post(app_client, [add_photo(app_client, data_dir)]).json()["job_id"])

    def fails(*a: object, **kw: object) -> None:
        raise error

    monkeypatch.setattr(jobs, "remember", fails)  # outside the per-photo handling
    assert run(app_client, job) == code


@pytest.mark.parametrize("during", [False, True])
def test_a_run_that_lost_its_job_stops(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, during: bool
) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(2)]
    job = str(post(app_client, ids).json()["job_id"])
    with db(app_client) as s, s.begin():
        row = s.get_one(Job, job)
        row.status, row.owner = JobStatus.RUNNING, "new run"
        payload = row.payload | {"_job": [job, "old run" if not during else "new run"]}
    rendered: list[int] = []
    real = downloads.picture_file

    def taken_over(*args: Any) -> Any:
        rendered.append(1)
        out = real(*args)
        with db(app_client) as s, s.begin():
            s.get_one(Job, job).owner = "another"
        return out

    monkeypatch.setattr(downloads, "picture_file", taken_over)
    with pytest.raises(jobs.JobLost):
        downloads.run_download(payload)
    assert len(rendered) == int(during)  # none without the job, and none after it is lost
    with db(app_client) as s:
        assert s.get_one(Job, job).payload["next"] == 0
    assert not os.listdir(folder(data_dir, job))  # nothing put into the new run's folder


def test_a_disk_too_full_for_the_temporary_folder(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = str(post(app_client, [add_photo(app_client, data_dir)]).json()["job_id"])

    def full(**kw: object) -> None:
        raise OSError(errno.EDQUOT, "full")

    monkeypatch.setattr(downloads, "TemporaryDirectory", full)
    assert run(app_client, job) == "disk_full"


def test_downloads_are_swept_hourly(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def sleep(seconds: float) -> None:
        calls.append(f"sleep {seconds:.0f}")
        if len(calls) > 60:
            raise asyncio.CancelledError

    monkeypatch.setattr(cleanup, "run_cleanup", lambda payload: calls.append("daily"))
    monkeypatch.setattr(cleanup, "prune_versions", lambda: None)
    monkeypatch.setattr(lowmem, "sweep", lambda data: None)
    monkeypatch.setattr(downloads, "sweep_all", lambda: calls.append("sweep"))
    monkeypatch.setattr(cleanup.asyncio, "sleep", sleep)
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(cleanup.daily())
    assert calls[:4] == ["daily", "sweep", "sleep 3600", "sweep"]
    assert calls.index("daily", 1) == 1 + 2 * 24  # the next day: after 24 sweeps
