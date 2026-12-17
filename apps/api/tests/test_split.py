import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import imaging, scans, split
from immascan_api.imaging import Rect
from immascan_api.jobs import JobError, JobLost
from immascan_api.models import Job, JobStatus, Photo, Scan
from numpy.typing import NDArray
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from synthetic import Print, iou, page


def add_scan(client: TestClient, data: Path, prints: list[Print], **kw: object) -> str:
    """Write a synthetic page and its scans row, as m01's save_scan would."""
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    (data / "scans").mkdir(exist_ok=True)
    with Session(engine) as s, s.begin():
        scan = Scan(source="import", path="", dpi=300, width=0, height=0)
        s.add(scan)
        s.flush()
        scan.path = f"scans/{scan.id}.tif"
        page(data / scan.path, prints, **{"size": A4, **kw})  # type: ignore[arg-type]
        img = pyvips.Image.new_from_file(str(data / scan.path))
        scan.width, scan.height, scan.bit_depth = img.width, img.height, 8
        return scan.id


def run_job(client: TestClient, kind: str, **payload: object) -> dict[str, object]:
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        job = Job(kind=kind, payload=payload)
        s.add(job)
        s.flush()
        job_id = job.id
    return wait_job(client, job_id)


def wait_job(client: TestClient, job_id: str) -> dict[str, object]:
    for _ in range(600):
        body: dict[str, object] = client.get(f"/api/jobs/{job_id}").json()
        if body["status"] in ("done", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish")


def preview(src: Path) -> tuple[NDArray[np.uint8], float]:
    """m01's preview of a 300 dpi page (~100 dpi) and its scale (page px per preview px)."""
    scans.make_preview(src, "p", 300)
    rgb = pyvips.Image.new_from_file(str(scans.preview_path(src, "p"))).numpy()
    return rgb, pyvips.Image.new_from_file(str(src)).width / rgb.shape[1]


@pytest.mark.parametrize("run", [1, 2])  # twice: each worker must see this test's data dir
def test_split_job_writes_preview(app_client: TestClient, data_dir: Path, run: int) -> None:
    scan_id = add_scan(app_client, data_dir, [Print(600, 800, 500, 700, 3, seed=run)])
    assert run_job(app_client, "scan_split", scan_id=scan_id)["status"] == "done"
    assert scans.preview_path(data_dir / f"scans/{scan_id}.tif", scan_id).is_file()


def test_split_job_fails_for_unknown_scan(app_client: TestClient) -> None:
    body = run_job(app_client, "scan_split", scan_id="nope")
    assert body["status"] == "failed"
    assert "scan_not_found" in str(body["error"])


# Golden pages: (prints, page options) on an A4 page at 300 dpi, so the preview is ~100 dpi
# like the real one. Prints are 6x4" (1800 x 1200 px) or close, with a 30 px white border.
A4 = (2480, 3508)
P = Print
PAGES: dict[str, tuple[list[Print], dict[str, Any]]] = {
    "angled": ([P(700, 800, 1200, 900, 4, seed=1), P(1950, 900, 900, 1200, -7, seed=2),
                P(1250, 2500, 1500, 1000, 1.5, seed=3)], {}),
    "touching": ([P(650, 600, 1200, 900, seed=1), P(1850, 600, 1200, 900, seed=2),
                  P(1200, 2300, 1500, 1000, 2, seed=3)], {}),
    "touching_unequal": ([P(700, 700, 1300, 1000, seed=1), P(1900, 640, 1100, 880, seed=2)], {}),
    # like the real probe page: an L of two prints 7 px apart, running off the page edges
    "narrow_gap_l_shape": ([P(1030, 740, 2060, 1480, seed=1), P(722, 2501, 1445, 2028, seed=2)],
                           {}),
    "off_page": ([P(400, 250, 1200, 900, 90, seed=1), P(1800, 3300, 900, 1200, 3, seed=2)], {}),
    "grey_noisy_lid": ([P(700, 800, 1200, 900, 4, seed=1), P(1700, 2400, 900, 1200, -7, seed=2)],
                       {"lid": (200, 200, 205), "lid_noise": 4}),
    "dark_sheet_borderless": ([P(700, 800, 1200, 900, 4, border=0, seed=1),
                               P(1700, 2400, 900, 1200, -7, border=0, seed=2)],
                              {"lid": (20, 20, 20), "lid_noise": 3}),
    "jpeg": ([P(700, 800, 1200, 900, 4, seed=1), P(1700, 2400, 900, 1200, -7, seed=2)],
             {"jpeg": 80}),
    "near_lid_colour": ([P(700, 800, 1200, 900, 4, seed=1), P(1950, 900, 900, 1200, -7, seed=2),
                         P(1250, 2500, 1500, 1000, 1.5, seed=3)],
                        {"lid": (243, 243, 243), "lid_noise": 1.5}),  # ~2 ΔE from the paper
    "paper_brighter_than_lid": ([P(700, 800, 1200, 900, 4, seed=1),
                                 P(1700, 2400, 900, 1200, -7, seed=2)],
                                {"lid": (235, 235, 235), "paper": (245, 245, 243)}),
    "sky_on_white_lid": ([P(700, 800, 1200, 900, 4, seed=1, sky=252),
                          P(1700, 2400, 900, 1200, -7, seed=2, sky=250)], {}),
    # bordered: a borderless picture as dark as the sheet has no visible edge at all
    "dark_on_dark_sheet": ([P(700, 800, 1200, 900, 4, seed=1, sky=22),
                            P(1700, 2400, 900, 1200, -7, seed=2, sky=24)],
                           {"lid": (20, 20, 20), "lid_noise": 3}),
}  # fmt: skip


def shifted(prints: list[Print], d: float) -> list[Print]:
    return [
        Print(p.cx + d, p.cy + d, p.w + d, p.h, p.angle, p.border, p.seed, p.sky) for p in prints
    ]


def detect_page(
    tmp_path: Path, prints: list[Print], **options: Any
) -> tuple[list[Rect], list[Any]]:
    """Page -> preview -> detect (with the full page for gutters), rects in page px."""
    src = tmp_path / ("p.jpg" if options.get("jpeg") else "p.tif")
    truths = page(src, prints, size=A4, **options)
    rgb, scale = preview(src)
    rects = imaging.detect(rgb, 300 / scale, imaging.open_image(src, access="random"))
    return [{k: v if k == "angle" else v * scale for k, v in r.items()} for r in rects], truths


def angle_error(a: float, b: float) -> float:
    return abs((a - b + 45) % 90 - 45)  # a print's sides repeat every 90°


@pytest.mark.parametrize("name", PAGES)
def test_detect_golden(tmp_path: Path, name: str) -> None:
    prints, options = PAGES[name]
    rects, truths = detect_page(tmp_path, prints, **options)
    assert len(rects) == len(prints)
    for r in rects:
        score, i = max((iou(r, t), i) for i, t in enumerate(truths))
        assert score >= 0.95, (name, i, r)
        assert angle_error(r["angle"], prints[i].angle) <= 0.5, (name, i, r)


@pytest.mark.parametrize("d", [0.3, 1, 1.5, 2, 3])
@pytest.mark.parametrize("name", ["touching", "touching_unequal"])
def test_touching_split_survives_subpixel_shifts(tmp_path: Path, name: str, d: float) -> None:
    """The edge shadow lands on the preview grid at any phase; the split must not care."""
    prints = shifted(PAGES[name][0], d)
    rects, truths = detect_page(tmp_path, prints)
    assert len(rects) == len(prints)
    assert all(max(iou(r, t) for t in truths) >= 0.95 for r in rects)


@pytest.mark.parametrize("colour", [30, 250])
def test_a_line_across_the_picture_does_not_split_the_print(tmp_path: Path, colour: int) -> None:
    """A crease, wire or thin bright line stops at the picture edge; a gutter would not."""
    truth = page(tmp_path / "p.tif", [Print(900, 1200, 1200, 800, 0, seed=5)])[0]
    img = pyvips.Image.new_from_file(str(tmp_path / "p.tif")).numpy().copy()
    img[1199:1202, 340:1460] = colour  # along the long side, through the middle
    pyvips.Image.new_from_array(img).write_to_file(str(tmp_path / "p.png"))
    rgb, scale = preview(tmp_path / "p.png")
    [r] = imaging.detect(rgb, 300 / scale)
    assert iou({k: v if k == "angle" else v * scale for k, v in r.items()}, truth) >= 0.95


def test_detect_ignores_a_speck_on_the_edge(tmp_path: Path) -> None:
    truth = page(tmp_path / "p.tif", [Print(700, 800, 700, 500, 2.5, seed=4)])[0]
    img = pyvips.Image.new_from_file(str(tmp_path / "p.tif")).numpy().copy()
    img[548:572, 1048:1072] = 30  # dust stuck to the top-right corner
    pyvips.Image.new_from_array(img).write_to_file(str(tmp_path / "p.png"))
    rgb, scale = preview(tmp_path / "p.png")
    [r] = imaging.detect(rgb, 300 / scale)
    r = {k: v if k == "angle" else v * scale for k, v in r.items()}
    assert iou(r, truth) >= 0.95 and angle_error(r["angle"], 2.5) <= 0.5


@pytest.mark.parametrize("bits", [8, 16])
def test_cut_straightens_at_source_depth(tmp_path: Path, bits: int) -> None:
    page(tmp_path / "p.tif", [Print(900, 1000, 800, 600, 6, border=40)], bits=bits)
    src = imaging.open_image(tmp_path / "p.tif", access="random")
    imaging.cut(src, {"cx": 900, "cy": 1000, "w": 800, "h": 600, "angle": 6}, tmp_path / "m.tif")
    out = pyvips.Image.new_from_file(str(tmp_path / "m.tif"))
    assert (out.width, out.height) == (800, 600)
    assert out.format == ("ushort" if bits == 16 else "uchar")
    px = out.numpy().astype(float) / (257 if bits == 16 else 1)
    # straight: the border strip is paper along its whole length, the picture starts after it
    assert px[5:35, 20:-20].mean() > 225 and px[:, 5:35].mean() > 225
    assert px[60:-60, 60:-60].mean() < 225


def test_straight_cut_off_the_page_keeps_its_place(tmp_path: Path) -> None:
    ramp = np.tile((np.arange(400) // 2).astype(np.uint8), (300, 1))  # value = x // 2
    pyvips.Image.new_from_array(ramp).write_to_file(str(tmp_path / "r.png"))
    page = imaging.open_image(tmp_path / "r.png", access="random")
    imaging.cut(page, {"cx": 50, "cy": 150, "w": 200, "h": 100, "angle": 0}, tmp_path / "m.tif")
    out = pyvips.Image.new_from_file(str(tmp_path / "m.tif")).numpy()
    assert out.shape[:2] == (100, 200)
    assert out[50, 150] == ramp[150, 100]  # output column c is page column c - 50


def test_open_image_refuses_other_formats(tmp_path: Path) -> None:
    pyvips.Image.black(4, 4).webpsave(str(tmp_path / "w.png"))  # a parser we never allow
    (tmp_path / "x.jpg").write_bytes(b"P6\n2 2\n255\n" + bytes(12))  # PPM named .jpg
    (tmp_path / "y.tif").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>'
    )
    for name in ("w.png", "x.jpg", "y.tif"):
        with pytest.raises(JobError, match="unsupported_image"):
            imaging.open_image(tmp_path / name)


def test_exif_orientation_is_ignored(tmp_path: Path) -> None:
    """Preview, rects and crops all work in the file's own pixels; the master carries no tag."""
    page(tmp_path / "p.jpg", [Print(600, 800, 500, 700, 0)], size=(1800, 1200), jpeg=90)
    img = pyvips.Image.new_from_file(str(tmp_path / "p.jpg")).copy()
    img.set_type(pyvips.GValue.gint_type, "orientation", 6)
    img.jpegsave(str(tmp_path / "o.jpg"))
    scans.make_preview(tmp_path / "o.jpg", "o", 300)
    prev = pyvips.Image.new_from_file(str(scans.preview_path(tmp_path / "o.jpg", "o")))
    assert prev.width > prev.height  # not turned by the tag
    src = imaging.open_image(tmp_path / "o.jpg", access="random")
    imaging.cut(src, {"cx": 600, "cy": 800, "w": 500, "h": 700, "angle": 0}, tmp_path / "m.tif")
    out = pyvips.Image.new_from_file(str(tmp_path / "m.tif"))
    assert (out.width, out.height, out.get("orientation")) == (500, 700, 1)  # 1 = tiff default


def photos(client: TestClient, scan_id: str) -> list[Photo]:
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        return list(s.scalars(select(Photo).where(Photo.scan_id == scan_id).order_by(Photo.index)))


THREE = PAGES["angled"][0]


def test_detect_endpoint_cuts_masters(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    res = app_client.post(f"/api/scans/{scan_id}/detect")
    assert res.status_code == 202
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    rows = photos(app_client, scan_id)
    assert [p.index for p in rows] == [0, 1, 2]
    assert all(p.status == "review" for p in rows)
    for p in rows:
        master = pyvips.Image.new_from_file(str(data_dir / p.master_path))
        assert abs(master.width - p.rect["w"]) <= 1 and abs(master.height - p.rect["h"]) <= 1
        assert p.deskew_deg == p.rect["angle"]
        assert (data_dir / "photos" / p.id / "preview.jpg").is_file()
    body = app_client.get(f"/api/scans/{scan_id}/rects").json()
    assert (body["width"], body["height"]) == A4
    assert [r["id"] for r in body["rects"]] == [p.id for p in rows]
    assert body["busy"] is False
    res = app_client.get(f"/api/scans/{scan_id}/preview")
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"


def test_sixteen_bit_page_through_the_job(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, THREE[:1], bits=16)
    assert run_job(app_client, "scan_split", scan_id=scan_id)["status"] == "done"
    [photo] = photos(app_client, scan_id)
    assert pyvips.Image.new_from_file(str(data_dir / photo.master_path)).format == "ushort"
    render_jobs = [
        j
        for j in app_client.get("/api/jobs", params={"kind": "photo_render"}).json()["items"]
        if j["payload"].get("photo_id") == photo.id
    ]
    assert len(render_jobs) == 1
    assert wait_job(app_client, render_jobs[0]["id"])["status"] == "done"
    res = app_client.get(f"/api/photos/{photo.id}/image", params={"variant": "render"})
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"
    img = pyvips.Image.new_from_buffer(res.content, "")
    assert img.format == "uchar"  # the pipeline output, 8-bit sRGB
    assert abs(img.width - photo.rect["w"]) <= 1 and abs(img.height - photo.rect["h"]) <= 1
    prev = app_client.get(f"/api/photos/{photo.id}/image", params={"variant": "preview"})
    assert prev.status_code == 200 and prev.headers["content-type"] == "image/jpeg"
    assert pyvips.Image.new_from_buffer(prev.content, "").format == "uchar"


def test_recut_is_served_fresh(app_client: TestClient, data_dir: Path) -> None:
    """The API process must not serve an old master/preview from the libvips cache."""
    scan_id = add_scan(app_client, data_dir, THREE[:1])
    run_job(app_client, "scan_split", scan_id=scan_id)
    [p] = photos(app_client, scan_id)
    url = f"/api/photos/{p.id}/image?variant="
    # the preview only: the full render is a stored file, not built by libvips in the request
    before = pyvips.Image.new_from_buffer(app_client.get(url + "preview").content, "").height
    rect = {**{k: p.rect[k] for k in ("cx", "cy", "angle")}, "w": 300, "h": 300, "id": p.id}
    res = app_client.put(f"/api/scans/{scan_id}/rects", json={"rects": [rect]})
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    img = pyvips.Image.new_from_buffer(app_client.get(url + "preview").content, "")
    assert img.height != before and img.width == img.height


def test_failed_recut_leaves_the_old_state(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan_id = add_scan(app_client, data_dir, THREE[:2])
    run_job(app_client, "scan_split", scan_id=scan_id)
    a, b = photos(app_client, scan_id)
    before = (data_dir / a.master_path).read_bytes()
    calls = 0
    real_cut = imaging.cut

    def flaky(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("disk full")
        real_cut(*args)

    monkeypatch.setattr(imaging, "cut", flaky)
    moved = [{**p.rect, "id": p.id, "w": p.rect["w"] - 50} for p in (a, b)]
    new = {"cx": 300, "cy": 3200, "w": 300, "h": 200, "angle": 0}
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, pytest.raises(OSError):
        split.apply_rects(s, data_dir, s.get_one(Scan, scan_id), [*moved, new])
    assert (data_dir / a.master_path).read_bytes() == before
    assert [p.rect for p in photos(app_client, scan_id)] == [a.rect, b.rect]
    assert sorted(x.name for x in (data_dir / "photos").iterdir()) == sorted([a.id, b.id])
    assert not list((data_dir / "photos").rglob("*.tmp.*"))


def test_unchanged_rects_are_not_cut_again(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, THREE[:1])
    run_job(app_client, "scan_split", scan_id=scan_id)
    [p] = photos(app_client, scan_id)
    stamp = (data_dir / p.master_path).stat().st_mtime_ns
    res = app_client.put(f"/api/scans/{scan_id}/rects", json={"rects": [{**p.rect, "id": p.id}]})
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    assert (data_dir / p.master_path).stat().st_mtime_ns == stamp


def test_redetect_keeps_matching_photos(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    run_job(app_client, "scan_split", scan_id=scan_id)
    first = photos(app_client, scan_id)
    app_client.patch(f"/api/photos/{first[1].id}", json={"rotation": 180})
    res = app_client.post(f"/api/scans/{scan_id}/detect")
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    again = photos(app_client, scan_id)
    assert [p.id for p in again] == [p.id for p in first]
    assert again[1].rotation == 180


def test_one_split_job_per_scan_at_a_time(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, [])
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():  # a job that no worker has picked up yet
        s.add(Job(kind="scan_crop", payload={"scan_id": scan_id}, status="running"))
    res = app_client.post(f"/api/scans/{scan_id}/detect")
    assert (res.status_code, res.json()["detail"]) == (409, "scan_busy")


def test_put_rects_keeps_listed_photos_and_drops_the_rest(
    app_client: TestClient, data_dir: Path
) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    run_job(app_client, "scan_split", scan_id=scan_id)
    a, b, c = photos(app_client, scan_id)
    moved = {"id": b.id, "cx": 1250, "cy": 700, "w": 400, "h": 600, "angle": -7}
    new = {"cx": 300, "cy": 2200, "w": 300, "h": 200, "angle": 0}
    res = app_client.put(f"/api/scans/{scan_id}/rects", json={"rects": [moved, new]})
    assert res.status_code == 202
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    rows = photos(app_client, scan_id)
    assert rows[0].id == b.id and rows[0].rect["w"] == 400 and rows[1].id not in (a.id, c.id)
    master = pyvips.Image.new_from_file(str(data_dir / rows[0].master_path))
    assert (master.width, master.height) == (400, 600)
    assert not (data_dir / "photos" / a.id).exists() and not (data_dir / "photos" / c.id).exists()


@pytest.mark.parametrize(
    ("rect", "code"),
    [
        ({"cx": 5000, "cy": 10, "w": 100, "h": 100, "angle": 0}, "rect_out_of_bounds"),
        ({"cx": 10, "cy": 10, "w": 100000, "h": 100, "angle": 0}, "rect_out_of_bounds"),
        ({"cx": 10, "cy": 10, "w": 4000, "h": 4000, "angle": 0}, "rect_out_of_bounds"),  # area
        ({"id": "not-mine", "cx": 10, "cy": 10, "w": 100, "h": 100, "angle": 0}, "unknown_photo"),
    ],
)
def test_put_rects_validates(
    app_client: TestClient, data_dir: Path, rect: dict[str, Any], code: str
) -> None:
    scan_id = add_scan(app_client, data_dir, [])
    res = app_client.put(f"/api/scans/{scan_id}/rects", json={"rects": [rect]})
    assert (res.status_code, res.json()["detail"]) == (422, code)


def test_put_rects_rejects_bad_numbers(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, [])
    url = f"/api/scans/{scan_id}/rects"
    ok = {"cx": 10, "cy": 10, "w": 100, "h": 100, "angle": 0}
    for bad in ({**ok, "w": 0}, {**ok, "angle": 400}, {**ok, "cx": "NaN"}):
        assert app_client.put(url, json={"rects": [bad]}).status_code == 422
    assert app_client.put(url, json={"rects": [ok] * 65}).status_code == 422


def test_resplit_refuses_to_drop_ready_photos(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    run_job(app_client, "scan_split", scan_id=scan_id)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    first = photos(app_client, scan_id)[0]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, first.id).status = "ready"
    assert app_client.post(f"/api/scans/{scan_id}/detect").json()["detail"] == "scan_locked"
    res = app_client.put(f"/api/scans/{scan_id}/rects", json={"rects": []})
    assert (res.status_code, res.json()["detail"]) == (409, "scan_locked")
    # re-cutting it is allowed and sends it back to review: the picture changed
    rect = {**first.rect, "id": first.id, "w": first.rect["w"] - 40}
    res = app_client.put(f"/api/scans/{scan_id}/rects", json={"rects": [rect]})
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    assert [(p.id, p.status) for p in photos(app_client, scan_id)] == [(first.id, "review")]


def test_unknown_scan_is_404(app_client: TestClient) -> None:
    for res in (
        app_client.post("/api/scans/nope/detect"),
        app_client.get("/api/scans/nope/rects"),
        app_client.get("/api/scans/nope/preview"),
    ):
        assert (res.status_code, res.json()["detail"]) == (404, "scan_not_found")


def test_rects_report_a_running_split(app_client: TestClient, data_dir: Path) -> None:
    scan_id = add_scan(app_client, data_dir, [])
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():  # the page was opened before the first split ended
        s.add(Job(kind="scan_split", payload={"scan_id": scan_id}, status=JobStatus.RUNNING))
    assert app_client.get(f"/api/scans/{scan_id}/rects").json()["busy"] is True


def test_split_run_that_lost_its_job_keeps_nothing(app_client: TestClient, data_dir: Path) -> None:
    """A run whose job was re-queued meanwhile cuts nothing: no rows, no files; the run that
    owns the job cuts as usual."""
    scan_id = add_scan(app_client, data_dir, THREE)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        job = Job(kind="scan_split", payload={}, status="running", owner="worker:now")
        s.add(job)
        s.flush()
        job_id = job.id
    with pytest.raises(JobLost):
        split.scan_split({"scan_id": scan_id, "_job": [job_id, "worker:before"]})
    assert photos(app_client, scan_id) == []
    assert not (data_dir / "photos").exists() or not list((data_dir / "photos").iterdir())
    split.scan_split({"scan_id": scan_id, "_job": [job_id, "worker:now"]})
    assert len(photos(app_client, scan_id)) == 3
