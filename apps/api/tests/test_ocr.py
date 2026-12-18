"""Printed border text (m30): the date parser, the one-hint rules, the photo API and the job."""

from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_api import imaging, jobs, ocr
from immascan_api.models import Job, JobStatus, Photo
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_photos import split_page
from test_restore import idle, row, scene
from test_split import wait_job

DET = imaging.weights_file(ocr.DET)
needs_ocr_model = pytest.mark.skipif(
    DET is None or imaging.weights_file(ocr.REC) is None,
    reason="OCR models missing: run scripts/dev_models.sh",
)


def month(y: int, m: int, last: int) -> dict[str, Any]:
    return {
        "kind": "month",
        "from": f"{y}-{m:02d}-01",
        "to": f"{y}-{m:02d}-{last}",
        "text": f"{y}-{m:02d}",
    }


def day(iso: str) -> dict[str, Any]:
    return {"kind": "exact", "from": iso, "to": iso, "text": iso}


@pytest.mark.parametrize(
    ("line", "date"),
    [
        ("JUN 74", month(1974, 6, 30)),
        ("OCT • 1979", month(1979, 10, 31)),
        ("12.08.1983", day("1983-08-12")),
        ("12/08/83", day("1983-08-12")),  # day first
        ("08/25/83", day("1983-08-25")),  # US order only when day first cannot be
        ("1O.O8.83", day("1983-08-10")),  # look-alike letters in a number
        ("APR191990", day("1990-04-19")),  # spaces lost
        ("JUN 7 1975", day("1975-06-07")),
        ("7 JUN 75", day("1975-06-07")),
        ("1979", None),  # a bare number: a year or a lab's order number
        ("MARCH 1980", month(1980, 3, 31)),
        ("SEPT 66", month(1966, 9, 30)),
        ("FEB 1980", month(1980, 2, 29)),
        ("$UB 1974", month(1974, 2, 28)),  # Ş read as $
        ("AĞU.83", month(1983, 8, 31)),
        ("EKI1969", month(1969, 10, 31)),
        ("OCT0BER 1987", month(1987, 10, 31)),
        ("JAN 12 74", day("1974-01-12")),
        ("DEC 25", None),  # a day or 2025: neither is offered
        ("MAY 05", None),
        ("DEC 31", None),
        ("JUN 30", None),
        ("DEC 32", month(1932, 12, 31)),
        ("05.05.05", day("2005-05-05")),  # two digits below 30: 20xx, as the web date field reads
        ("No 1983", None),  # a bare year only as the whole line
        ("KODAK", None),
        ("0457 12", None),
        ("12 83", None),
        ("36 EXP", None),
        ("31.02.1980", None),
        ("JUN 2999", None),
        ("1850", None),
    ],
)
def test_parse(line: str, date: dict[str, Any] | None) -> None:
    assert ocr.parse(line) == date


def test_one_hint_per_print() -> None:
    assert ocr.hint([("JUN 74", 0.95, True)]) == (month(1974, 6, 30), "JUN 74")
    assert ocr.hint([("JUN 74", 0.6, True)]) is None  # not sure enough
    assert ocr.hint([("JUN 74", 0.95, False)]) is None  # in the picture, not on the border
    # the more exact of two agreeing lines
    assert ocr.hint([("OCT 1979", 0.9, True), ("12.10.1979", 0.9, True)]) == (
        day("1979-10-12"),
        "12.10.1979",
    )
    # a four-digit year overrules a cut two-digit reading
    assert ocr.hint([("AGU19", 0.94, True), ("AGU1955", 1.0, True)]) == (
        month(1955, 8, 31),
        "AGU1955",
    )
    assert ocr.hint([("MAY 1962", 0.9, True), ("JUN 1974", 0.9, True)]) is None  # contradiction


def test_printed_keeps_confident_border_lines() -> None:
    assert ocr.printed([("x", 0.3, True), ("CAFE", 0.99, False)]) is None
    assert ocr.printed([("ANTALYA", 0.99, True), ("JUN 74", 0.9, True)]) == {
        "lines": ["ANTALYA", "JUN 74"],
        "date": month(1974, 6, 30),
        "date_line": "JUN 74",
    }


def test_border_depth() -> None:
    band = np.full((150, 600, 3), 235, np.uint8)
    band[60:] = 90  # the picture starts at row 60
    cv2.putText(band, "JUN 74", (100, 45), cv2.FONT_HERSHEY_SIMPLEX, 1, (40, 40, 40), 2)
    assert 58 <= ocr._border(band) <= 62
    band[:] = (scene(150, 600) * 255).astype(np.uint8)  # borderless: picture from the edge on
    assert ocr._border(band) == 0


def test_hint_in_the_photo_api_and_dismiss(app_client: TestClient, data_dir: Path) -> None:
    p = split_page(app_client, data_dir)[0]
    idle(app_client)
    assert app_client.get(f"/api/photos/{p.id}").json()["printed"] is None  # no weights here
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, p.id).printed = ocr.printed([("JUN 74", 0.9, True)])
    body = app_client.get(f"/api/photos/{p.id}").json()
    assert body["printed"] == {
        "lines": ["JUN 74"],
        "date": month(1974, 6, 30),
        "date_line": "JUN 74",
    }
    assert body["date"]["kind"] == "none"  # a hint is never written by itself
    res = app_client.patch(f"/api/photos/{p.id}", json={"printed_dismissed": True})
    assert res.status_code == 200 and res.json()["printed"] is None
    assert (
        app_client.patch(f"/api/photos/{p.id}", json={"printed_dismissed": False}).status_code
        == 422
    )


def test_a_new_cut_drops_the_old_text(app_client: TestClient, data_dir: Path) -> None:
    p = split_page(app_client, data_dir)[0]
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, p.id).printed = ocr.printed([("JUN 74", 0.9, True)])
    moved = {**p.rect, "id": p.id, "w": p.rect["w"] - 20}
    res = app_client.put(f"/api/scans/{p.scan_id}/rects", json={"rects": [moved]})
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    idle(app_client)
    assert row(app_client, p.id).printed is None
    # no weights in this install: nothing queued, nothing pending (Review stops polling)
    assert app_client.get("/api/jobs?kind=photo_ocr").json()["items"] == []
    assert app_client.get(f"/api/photos/{p.id}").json()["printed_pending"] is False


def bordered_print(text: str) -> np.ndarray:
    """A synthetic print (BGR, 1600 px long side) on white paper with `text` in its foot border."""
    pic = (scene(1000, 1460) * 255).astype(np.uint8)[..., ::-1]
    img = cv2.copyMakeBorder(pic, 40, 140, 70, 70, cv2.BORDER_CONSTANT, value=(228, 236, 240))
    cv2.putText(
        img, text, (1300, 1120), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (60, 50, 45), 2, cv2.LINE_AA
    )
    return np.ascontiguousarray(img)


@needs_ocr_model
def test_reads_a_lab_date_in_any_quarter_turn(ocr_model: None) -> None:
    assert ocr.available(), "OCR weights do not match their pinned sha256"
    img = bordered_print("JUN 74")
    for k, side in enumerate(("bottom", "right", "top", "left")):  # the foot, turned
        sides: list[str] = []
        lines = ocr.read(np.ascontiguousarray(np.rot90(img, k)), sides)
        found = ocr.hint(lines)
        assert found is not None and found[0] == month(1974, 6, 30), k
        assert len(sides) == len(lines) and sides[[t for t, *_ in lines].index(found[1])] == side
    plain = img.copy()
    plain[1050:] = (228, 236, 240)
    assert ocr.printed(ocr.read(plain)) is None


@pytest.fixture
def ocr_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shows the OCR models again; request it before app_client (workers copy the env)."""
    assert DET is not None
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(DET.parent))


@needs_ocr_model
def test_the_job_finds_no_text_on_plain_prints(
    ocr_model: None, app_client: TestClient, data_dir: Path
) -> None:
    rows = split_page(app_client, data_dir)
    assert all(p.printed_pending for p in rows)  # each cut queued a read
    idle(app_client)
    kinds = app_client.get("/api/jobs?kind=photo_ocr").json()["items"]
    assert len(kinds) == len(rows) and all(j["status"] == "done" for j in kinds)
    for p in rows:
        after = row(app_client, p.id)
        assert after.printed is None and not after.printed_pending


def test_a_band_without_paper_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "_sessions", lambda *a: (None, None, []))
    seen: list[int] = []
    monkeypatch.setattr(ocr, "_detect", lambda det, band: seen.append(band.shape[0]) or [])
    ocr.read(np.ascontiguousarray((scene(1000, 1500) * 255).astype(np.uint8)))  # borderless
    assert seen == []
    ocr.read(bordered_print("JUN 74"))
    assert len(seen) == 4


def test_recognition_runs_in_small_batches() -> None:
    sizes: list[int] = []

    class Rec:
        def get_inputs(self) -> list[Any]:
            return [type("I", (), {"name": "x"})()]

        def run(self, _: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
            sizes.append(len(feed["x"]))
            out = np.zeros((len(feed["x"]), 5, 3), np.float32)
            out[:, 0, 1] = 1  # "a" then blanks
            out[:, 1:, 0] = 1
            return [out]

    crops = [np.full((20, 60, 3), 200, np.uint8)] * 40
    assert ocr._recognise(Rec(), ["", "a", " "], crops) == [("a", 1.0)] * 40
    assert sizes == [16, 16, 8]


def _ocr_job(engine: Engine, photo_id: str, status: str) -> str:
    with Session(engine) as s, s.begin():
        job = Job(kind="photo_ocr", payload={"photo_id": photo_id}, status=status, owner="w:1")
        s.add(job)
        s.flush()
        return job.id


def test_a_failed_read_ends_the_wait(app_client: TestClient, data_dir: Path) -> None:
    p = split_page(app_client, data_dir)[0]
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, p.id).printed_pending = True
    job_id = _ocr_job(engine, p.id, JobStatus.RUNNING)
    jobs._finish(engine, job_id, "w:1", "worker_crashed")  # an error or a crashed worker
    assert not row(app_client, p.id).printed_pending
    # a newer cut queued another read: that one ends the wait
    with Session(engine) as s, s.begin():
        s.get_one(Photo, p.id).printed_pending = True
    job_id = _ocr_job(engine, p.id, JobStatus.RUNNING)
    queued = _ocr_job(engine, p.id, JobStatus.QUEUED)
    jobs._finish(engine, job_id, "w:1", "boom")
    assert row(app_client, p.id).printed_pending
    with Session(engine) as s, s.begin():
        s.delete(s.get_one(Job, queued))


def test_a_running_read_does_not_hold_up_a_delete(app_client: TestClient, data_dir: Path) -> None:
    p = split_page(app_client, data_dir)[0]
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    _ocr_job(engine, p.id, JobStatus.RUNNING)
    assert app_client.delete(f"/api/photos/{p.id}").status_code == 204
