"""Settings > Debug for the border-text reads (m33): one `ocr_log` row per read, its outcome."""

import csv
import io
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_api import ocr
from immascan_api.models import OcrLog, OrientationLog
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_photos import split_page
from test_restore import idle
from test_split import wait_job

URL = "/api/settings/ocr/debug"
HINT = [("ANTALYA", 0.99, True), ("JUN 74", 0.912, True), ("CAFE", 0.99, False)]
SIDES = ["top", "bottom", "left"]


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`ocr.read` stand-in: returns `lines` (sides from SIDES), or calls `then` first."""
    plan: dict[str, Any] = {"lines": HINT, "then": None}

    def fake(bgr: np.ndarray, sides: list[str] | None = None) -> list[ocr.Line]:
        if plan["then"]:
            plan["then"]()
        assert sides is not None and bgr.ndim == 3
        sides += SIDES[: len(plan["lines"])]
        return list(plan["lines"])

    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "read", fake)
    return plan


def by_photo(client: TestClient) -> dict[str, dict[str, Any]]:
    return {r["photo_id"]: r for r in client.get(f"{URL}/log.json").json()}


def photos(client: TestClient, data: Path) -> list[str]:
    client.put("/api/settings/orientation/debug", json={"enabled": True})
    rows = split_page(client, data)
    idle(client)
    return [p.id for p in rows]


def test_off_logs_nothing(app_client: TestClient, data_dir: Path, reads: dict[str, Any]) -> None:
    a = split_page(app_client, data_dir)[0].id
    idle(app_client)
    ocr.photo_ocr({"photo_id": a})
    assert app_client.get(URL).json()["rows"] == 0


def test_rows_and_the_users_answer(
    app_client: TestClient, data_dir: Path, reads: dict[str, Any]
) -> None:
    a, b, c = photos(app_client, data_dir)
    for p in (a, b):
        ocr.photo_ocr({"photo_id": p})
    reads["lines"] = [("x", 0.3, True)]
    ocr.photo_ocr({"photo_id": c})
    row = by_photo(app_client)[a]
    assert row["outcome"] == "pending" and row["version"] and row["ms"] >= 0
    assert (row["date_line"], row["confidence"], row["master_side"]) == ("JUN 74", 0.912, "bottom")
    assert (row["date_from"], row["date_to"], row["precision"]) == (
        "1974-06-01", "1974-06-30", "month",
    )  # fmt: skip
    assert row["det_model"] == ocr.DET and row["error"] is None and row["final_from"] is None
    assert row["lines"][2] == {
        "text": "CAFE", "confidence": 0.99, "on_border": False, "master_side": "left",
    }  # fmt: skip
    assert by_photo(app_client)[c]["outcome"] == "no_text"

    hint = app_client.get(f"/api/photos/{a}").json()["printed"]["date"]
    app_client.patch(f"/api/photos/{a}", json={"date": hint})  # Apply
    app_client.patch(f"/api/photos/{a}", json={"printed_dismissed": True})  # the place lines
    app_client.patch(f"/api/photos/{b}", json={"printed_dismissed": True})
    year = {"kind": "year", "from": "1975-01-01", "to": "1975-12-31", "text": "1975"}
    app_client.patch("/api/photos", json={"ids": [b, c], "date": year})  # by hand
    by = by_photo(app_client)
    assert (by[a]["outcome"], by[a]["final_precision"], by[a]["final_to"]) == (
        "applied", "month", "1974-06-30",
    )  # fmt: skip
    assert (by[b]["outcome"], by[b]["final_from"]) == ("dismissed", "1975-01-01")
    assert (by[c]["outcome"], by[c]["final_precision"], by[c]["settled_at"] is not None) == (
        "no_text", "year", True,
    )  # fmt: skip
    assert app_client.get(URL).json() == {
        "rows": 3, "pending": 0, "applied": 1, "corrected": 0, "dismissed": 1, "ignored": 0,
        "no_text": 1, "failed": 0, "deleted": 0,
    }  # fmt: skip

    r = app_client.get(f"{URL}/log.csv")
    assert r.status_code == 200 and "immascan-ocr-log.csv" in r.headers["content-disposition"]
    lines = list(csv.DictReader(io.StringIO(r.text)))
    assert len(lines) == 3 and '"text": "ANTALYA"' in lines[0]["lines"]

    # one Clear for both logs
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        assert s.query(OrientationLog).count() > 0
    assert app_client.delete("/api/settings/orientation/debug/log").status_code == 204
    with Session(engine) as s:
        assert s.query(OrientationLog).count() == 0 and s.query(OcrLog).count() == 0


def test_corrected_ignored_and_a_new_master(
    app_client: TestClient, data_dir: Path, reads: dict[str, Any]
) -> None:
    app_client.put("/api/settings/orientation/debug", json={"enabled": True})
    p, q, r = split_page(app_client, data_dir)
    idle(app_client)
    for x in (p, q, r):
        ocr.photo_ocr({"photo_id": x.id})
    year = {"kind": "year", "from": "1975-01-01", "to": "1975-12-31", "text": "1975"}
    app_client.patch(f"/api/photos/{p.id}", json={"date": year})  # another date than the hint
    app_client.patch("/api/photos", json={"ids": [p.id, q.id], "status": "ready"})
    by = by_photo(app_client)
    assert (by[p.id]["outcome"], by[p.id]["final_precision"]) == ("corrected", "year")
    assert (by[q.id]["outcome"], by[q.id]["final_from"]) == ("ignored", None)  # left alone

    # a new master for r: its old row closes, the new read gets the date edits
    rects = [
        {**x.rect, "id": x.id} | ({"w": x.rect["w"] - 20} if x is r else {}) for x in (p, q, r)
    ]
    res = app_client.put(f"/api/scans/{r.scan_id}/rects", json={"rects": rects})
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    idle(app_client)
    ocr.photo_ocr({"photo_id": r.id})
    hint = app_client.get(f"/api/photos/{r.id}").json()["printed"]["date"]
    app_client.patch(f"/api/photos/{r.id}", json={"date": hint})
    rows = [x for x in app_client.get(f"{URL}/log.json").json() if x["photo_id"] == r.id]
    assert [(x["outcome"], x["final_from"]) for x in rows] == [
        ("deleted", None), ("applied", "1974-06-01"),
    ]  # fmt: skip
    # settled rows keep their outcome through a re-cut and a delete
    assert app_client.delete(f"/api/photos/{q.id}").status_code == 204
    by = by_photo(app_client)
    assert (by[p.id]["outcome"], by[q.id]["outcome"]) == ("corrected", "ignored")


def test_an_ignored_row_is_scored_by_a_later_date_edit(
    app_client: TestClient, data_dir: Path, reads: dict[str, Any]
) -> None:
    app_client.put("/api/settings/orientation/debug", json={"enabled": True})
    (q, *_) = split_page(app_client, data_dir)
    idle(app_client)
    ocr.photo_ocr({"photo_id": q.id})
    app_client.patch("/api/photos", json={"ids": [q.id], "status": "ready"})
    assert by_photo(app_client)[q.id]["outcome"] == "ignored"
    hint = app_client.get(f"/api/photos/{q.id}").json()["printed"]["date"]
    app_client.patch(f"/api/photos/{q.id}", json={"date": hint})  # Apply, after the fact
    assert by_photo(app_client)[q.id]["outcome"] == "applied"


def test_deleted_photos(app_client: TestClient, data_dir: Path, reads: dict[str, Any]) -> None:
    a, b, c = photos(app_client, data_dir)
    ocr.photo_ocr({"photo_id": a})
    assert app_client.delete(f"/api/photos/{a}").status_code == 204  # before the user decided

    def delete(p: str, then: Callable[[], None] = lambda: None) -> Callable[[], None]:
        return lambda: (app_client.delete(f"/api/photos/{p}").status_code == 204) and then()

    reads["then"] = delete(b)  # deleted while it is read: the read does not block a delete
    ocr.photo_ocr({"photo_id": b})

    def boom() -> None:
        raise RuntimeError("/data/photos/x/master.tif")

    reads["then"] = delete(c, boom)  # and the read then fails
    ocr.photo_ocr({"photo_id": c})  # no raise: a deleted photo's read ends quietly
    by = by_photo(app_client)
    assert [by[p]["outcome"] for p in (a, b, c)] == ["deleted"] * 3
    assert by[c]["error"] == "RuntimeError"  # the class, never the message (a path)


def test_a_failed_read_is_logged(
    app_client: TestClient, data_dir: Path, reads: dict[str, Any]
) -> None:
    a = photos(app_client, data_dir)[0]

    def boom() -> None:
        raise RuntimeError("onnxruntime")

    reads["then"] = boom
    with pytest.raises(RuntimeError):
        ocr.photo_ocr({"photo_id": a})
    (row,) = app_client.get(f"{URL}/log.json").json()
    assert (row["outcome"], row["error"], row["lines"]) == ("failed", "RuntimeError", [])


def test_the_log_never_fails_the_read_or_the_edit(
    app_client: TestClient, data_dir: Path, reads: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    a = photos(app_client, data_dir)[0]
    det = ocr.DET
    monkeypatch.setattr(ocr, "DET", object())  # the row cannot be stored (not JSON)
    ocr.photo_ocr({"photo_id": a})
    body = app_client.get(f"/api/photos/{a}").json()
    assert body["printed"]["date_line"] == "JUN 74" and not body["printed_pending"]
    assert app_client.get(URL).json()["rows"] == 0

    monkeypatch.setattr(ocr, "DET", det)
    ocr.photo_ocr({"photo_id": a})

    def broken() -> str:
        raise RuntimeError("clock")

    monkeypatch.setattr("immascan_api.ocr_debug.now", broken)
    res = app_client.patch(f"/api/photos/{a}", json={"date": body["printed"]["date"]})
    assert res.status_code == 200 and res.json()["date"]["kind"] == "month"
    assert by_photo(app_client)[a]["final_from"] is None


def test_csv_cells_never_run_as_formulas(
    app_client: TestClient, data_dir: Path, reads: dict[str, Any]
) -> None:
    a = photos(app_client, data_dir)[0]
    reads["lines"] = [("=HYPERLINK(1) JUN 74", 0.95, True)]
    ocr.photo_ocr({"photo_id": a})
    (line,) = csv.DictReader(io.StringIO(app_client.get(f"{URL}/log.csv").text))
    assert line["date_line"] == "'=HYPERLINK(1) JUN 74" and line["lines"].startswith("[")
    (row,) = app_client.get(f"{URL}/log.json").json()
    assert row["date_line"] == "=HYPERLINK(1) JUN 74"  # JSON as read


def test_log_needs_a_session(anon_client: TestClient) -> None:
    assert anon_client.get(f"{URL}/log.csv").status_code == 401
