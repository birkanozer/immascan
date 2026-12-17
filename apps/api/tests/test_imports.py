"""Import, preview and platform routes. Images are synthetic."""

import io
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from immascan_api import imports, jobs, mdns, scans, support
from immascan_api.jobs import JobError
from immascan_api.main import create_app
from immascan_api.models import Job, Scan
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session


def image(fmt: str, size: tuple[int, int] = (40, 30), mode: str = "RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, "white").save(buf, fmt)
    return buf.getvalue()


def upload(client: TestClient, *files: tuple[str, bytes]) -> Any:
    return client.post(
        "/api/imports", files=[("files", (n, b, "application/octet-stream")) for n, b in files]
    )


@pytest.fixture(autouse=True)
def no_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """shortcut: the shared forkserver worker keeps the first test's IMMASCAN_DATA, so tests run
    the handlers inline; the dispatcher itself is only covered by the failing-job test in
    test_scanning (the error is a code and the job finishes), upgrade with a per-test pool."""
    monkeypatch.setitem(jobs.HANDLERS, "import", jobs.noop)


def run(item: dict[str, Any]) -> None:
    """Run the import job of one response item as the worker would."""
    imports.import_job(item["job"]["payload"])


def test_import_run_that_lost_its_job_adds_no_scan_and_keeps_the_upload(
    app_client: TestClient, data_dir: Path
) -> None:
    [item] = upload(app_client, ("a.jpg", image("JPEG"))).json()["items"]
    payload = item["job"]["payload"]
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Job, item["job"]["id"]).status = "running"
        s.get_one(Job, item["job"]["id"]).owner = "worker:now"
    with pytest.raises(jobs.JobLost):
        imports.import_job({**payload, "_job": [item["job"]["id"], "worker:before"]})
    assert app_client.get("/api/scans").json()["items"] == []
    assert (data_dir / payload["path"]).is_file()  # the input of the run that owns the job
    imports.import_job({**payload, "_job": [item["job"]["id"], "worker:now"]})
    assert len(app_client.get("/api/scans").json()["items"]) == 1


def test_good_files_become_scans_with_true_depth(app_client: TestClient, data_dir: Path) -> None:
    files = [
        ("../../etc/a.jpg", image("JPEG")),
        ("b.png", image("PNG", mode="I;16")),
        ("c.tif", image("TIFF")),
    ]
    r = upload(app_client, *files)
    assert r.status_code == 202
    items = r.json()["items"]
    assert items[0]["name"] == "a.jpg"  # no directories
    for i in items:
        run(i)
    scans = {s["original_name"]: s for s in app_client.get("/api/scans").json()["items"]}
    assert set(scans) == {"a.jpg", "b.png", "c.tif"}
    assert scans["b.png"]["bit_depth"] == 16 and scans["a.jpg"]["bit_depth"] == 8
    assert (scans["a.jpg"]["source"], scans["a.jpg"]["width"]) == ("import", 40)
    scan_files = [p for p in (data_dir / "scans").iterdir() if ".preview" not in p.name]
    assert sorted(p.suffix for p in scan_files) == [".jpg", ".png", ".tif"]
    assert len(list((data_dir / "scans").glob("*.preview.jpg"))) == 3


def test_bad_magic_and_oversize_are_refused_while_streaming(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_MAX_UPLOAD_MB", "1")
    big = b"\xff\xd8\xff" + b"0" * 1_100_000
    r = upload(
        app_client, ("x.jpg", b"GIF89a" + b"0" * 20), ("big.jpg", big), ("ok.jpg", image("JPEG"))
    )
    assert [(i["error"], i["job"] is None) for i in r.json()["items"]] == [
        ("unsupported_file_type", True),
        ("file_too_large", True),
        (None, False),
    ]
    assert [p.suffix for p in (data_dir / "scans").iterdir()] == [".jpg"]  # no .part left


def test_malformed_requests(app_client: TestClient, data_dir: Path) -> None:
    r = app_client.post("/api/imports", content=b"x", headers={"Content-Type": "text/plain"})
    assert (r.status_code, r.json()["detail"]) == (422, "invalid_upload")
    r = app_client.post("/api/imports", data={"note": "no file"}, files={"n": ("", b"")})
    assert (r.status_code, r.json()["detail"]) == (422, "no_files")
    head = b'--b\r\nContent-Disposition: form-data; name="files"; filename="a.jpg"\r\n\r\n'
    body = head + b"\xff\xd8\xff..."
    r = app_client.post(
        "/api/imports", content=body, headers={"Content-Type": "multipart/form-data; boundary=b"}
    )
    assert (r.status_code, r.json()["detail"]) == (422, "invalid_upload")  # cut off mid-file
    assert list((data_dir / "scans").iterdir()) == []


def test_pixel_limit_and_foreign_formats_fail_the_job_and_delete_the_file(
    app_client: TestClient, data_dir: Path
) -> None:
    huge = image("PNG", (17_000, 12_000), "1")  # 204 Mpx, tiny on disk
    r = upload(app_client, ("huge.png", huge))
    with pytest.raises(JobError, match="image_too_large"):
        run(r.json()["items"][0])
    # right magic, nothing decodable behind it
    r = upload(app_client, ("junk.png", b"\x89PNG\r\n\x1a\n" + b"junk"))
    with pytest.raises(JobError, match="unsupported_image"):
        run(r.json()["items"][0])
    assert app_client.get("/api/scans").json()["items"] == []
    assert list((data_dir / "scans").iterdir()) == []


def test_preview_is_made_by_the_job_small_and_only_served_by_the_route(
    app_client: TestClient, data_dir: Path
) -> None:
    r = upload(app_client, ("wide.tif", image("TIFF", (4000, 3000), "RGBA")))
    run(r.json()["items"][0])
    sid = app_client.get("/api/scans").json()["items"][0]["id"]
    cache = data_dir / "scans" / f"{sid}.preview.jpg"
    assert cache.exists()  # the worker made it, not the request
    p = app_client.get(f"/api/scans/{sid}/preview")
    assert p.status_code == 200 and p.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(p.content)).size == (1600, 1200)
    assert (
        not list((data_dir / "scans").glob("*.part"))
        and len(list((data_dir / "scans").iterdir())) == 2
    )
    cache.unlink()
    assert app_client.get(f"/api/scans/{sid}/preview").json()["detail"] == "preview_not_ready"
    assert app_client.get("/api/scans/nope/preview").json()["detail"] == "scan_not_found"


def test_foreign_formats_never_reach_other_libvips_loaders(
    app_client: TestClient, data_dir: Path
) -> None:
    (data_dir / "scans").mkdir(parents=True)
    gif = data_dir / "scans" / "x.jpg"  # libvips would sniff and parse this with gifload
    gif.write_bytes(b"GIF89a\x01\x00\x01\x00\x00\x00\x00;")
    with pytest.raises(JobError, match="unsupported_image"):
        scans.open_image(gif)


def test_startup_sweeps_partial_files(data_dir: Path) -> None:
    kept, parts = [], []
    for sub, keep_name, part_names in (
        ("scans", "a.jpg", ("b.part",)),
        ("tiles", "r.pmtiles", ("r.123.part",)),
        ("geo", "TR.zip", ("TR.123.part", "TR.zip.123.part")),
    ):
        (data_dir / sub).mkdir(parents=True)
        k = data_dir / sub / keep_name
        k.write_bytes(b"x")
        kept.append(k)
        for name in part_names:
            p = data_dir / sub / name
            p.write_bytes(b"x")
            parts.append(p)
    with TestClient(create_app()):
        assert all(k.exists() for k in kept)
        assert not any(p.exists() for p in parts)


def test_startup_leaves_worker_parts_in_worker_mode(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_DISPATCH", "worker")
    for sub in ("scans", "tiles", "geo"):
        (data_dir / sub).mkdir(parents=True)
        (data_dir / sub / "x.part").write_bytes(b"x")
    with TestClient(create_app()):
        assert not (data_dir / "scans" / "x.part").exists()
        assert (data_dir / "tiles" / "x.part").exists()
        assert (data_dir / "geo" / "x.part").exists()


def test_platform_reports_this_install(
    app_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = tmp_path / "net"
    for name, physical in (("eth0", True), ("docker0", False)):
        (net / name).mkdir(parents=True)
        (net / name / "operstate").write_text("up\n")
        if physical:
            (net / name / "device").mkdir()
    monkeypatch.setattr(mdns, "SYS_NET", net)
    monkeypatch.setattr(support, "USB_BUS", tmp_path / "no-usb")
    libs = tmp_path / "sane"
    libs.mkdir()
    (libs / "libsane-pixma.so.1").write_bytes(b"")
    (libs / "libsane-epsonscan2.so.1").symlink_to("../epsonscan2/libsane-epsonscan2.so")
    monkeypatch.setattr(support, "SANE_LIBS", str(libs / "libsane-*.so.1"))
    body = app_client.get("/api/platform").json()
    assert body["mdns"] is True and body["usb_bus"] is False
    assert body["scanners"] == {"sane": 0, "escl": 0}
    assert body["sane_backends"] == ["pixma"] and body["arch"]  # no driver prepared: no epsonscan2
    assert body["epsonscan2"]["state"] == "absent"
    assert body["worker"] is None  # the app container runs every job
    assert body["matrix"]["platforms"] == list(support.PLATFORMS)
    assert {f["id"] for f in body["matrix"]["features"]} >= {"import", "escl_url", "usb_sane"}
    (net / "eth0" / "device").rmdir()  # only virtual interfaces left: bridge networking
    assert app_client.get("/api/platform").json()["mdns"] is False


def test_pixel_limit_is_for_imports_not_for_scans(app_client: TestClient, data_dir: Path) -> None:
    from immascan_api import scans

    (data_dir / "scans").mkdir(parents=True, exist_ok=True)
    path = data_dir / "scans" / "big.png"
    path.write_bytes(image("PNG", (17_000, 12_000), "1"))
    with Session(app_client.app.state.engine) as db:  # type: ignore[attr-defined]
        scan = scans.save_scan(db, data_dir, path, source="scan", dpi=2400)
        assert (scan.width, scan.height, scan.bit_depth) == (17_000, 12_000, 1)


@pytest.mark.parametrize(
    ("query", "stored"), [("", None), ("?auto_colour=true", True), ("?auto_colour=false", False)]
)
def test_import_carries_the_colour_choice_to_the_scan(
    app_client: TestClient, query: str, stored: bool | None
) -> None:
    r = app_client.post(
        f"/api/imports{query}", files=[("files", ("a.jpg", image("JPEG"), "image/jpeg"))]
    )
    item = r.json()["items"][0]
    run(item)
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        assert s.scalars(select(Scan.auto_colour)).one() is stored
    assert (
        app_client.post(
            "/api/imports?auto_colour=maybe", files=[("files", ("a.jpg", b"x"))]
        ).status_code
        == 422
    )
