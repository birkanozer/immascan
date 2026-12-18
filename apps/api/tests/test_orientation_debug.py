import csv
import io
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_api import imaging, orientation, split
from immascan_api.models import OrientationLog, Photo
from numpy.typing import NDArray
from sqlalchemy import select
from sqlalchemy.orm import Session
from synthetic import Print
from test_split import add_scan

URL = "/api/settings/orientation/debug"


@pytest.fixture(autouse=True)
def models(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stand-ins for both models: v1 says 90 (sure), v2 says 270 (unsure); `called` lists them."""
    called: list[str] = []

    def fake(name: str, k: int, p: float):  # type: ignore[no-untyped-def]
        def probs(bgr: NDArray[np.uint8]) -> NDArray[np.float32]:
            assert max(bgr.shape[:2]) == imaging.ORIENT_LONG_SIDE
            called.append(name)
            out = np.full(4, (1 - p) / 3, np.float32)
            out[k] = p
            return out

        return probs

    monkeypatch.setattr(imaging, "_probs_v1", fake("v1", 1, 0.95))
    monkeypatch.setattr(imaging, "_probs_v2", fake("v2", 3, 0.6))
    monkeypatch.setattr(imaging, "v2_ready", lambda: True)
    monkeypatch.setattr(orientation, "queue_first_benchmark", lambda _: None)  # no job mid-test
    monkeypatch.delenv("IMMASCAN_ORIENTATION", raising=False)
    return called


def cut(client: TestClient, data: Path, n: int = 2) -> list[str]:
    prints = [Print(900, 900 + 1200 * i, 1000, 700, seed=3 + i) for i in range(n)]
    scan_id = add_scan(client, data, prints)
    split.scan_split({"scan_id": scan_id})  # in this process, so the stand-ins are used
    engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        return list(s.scalars(select(Photo.id).where(Photo.scan_id == scan_id)))


def counts(client: TestClient) -> tuple[int, int, int, int, int]:
    d = client.get(URL).json()
    return d["rows"], d["accepted"], d["corrected"], d["pending"], d["deleted"]


def test_off_by_default_logs_nothing(
    app_client: TestClient, data_dir: Path, models: list[str]
) -> None:
    assert app_client.get(URL).json() == {
        "enabled": False, "rows": 0, "accepted": 0, "corrected": 0, "pending": 0, "deleted": 0,
    }  # fmt: skip
    assert len(cut(app_client, data_dir)) == 2
    assert counts(app_client) == (0, 0, 0, 0, 0) and models == ["v1", "v1"]  # only the model in use


def test_log_records_both_models_and_the_users_answer(
    app_client: TestClient, data_dir: Path, models: list[str]
) -> None:
    assert app_client.put(URL, json={"enabled": True}).json()["enabled"] is True
    a, b = cut(app_client, data_dir)
    # v1 decides in the cut; v2 scores each photo after its commit
    assert models == ["v1", "v1", "v2", "v2"]
    assert counts(app_client) == (2, 0, 0, 2, 0)
    rows = app_client.get(f"{URL}/log.json").json()
    row = rows[0]
    assert (row["model"], row["decided_by"], row["rotation"], row["unsure"]) == (
        "v1", "default", 90, False,
    )  # fmt: skip
    assert row["v1_90"] == 0.95 and row["v2_270"] == 0.6 and row["v1_ms"] >= 0
    assert row["model_sha256"] == imaging.ORIENT_MODEL_SHA256 and row["threshold"] == 0.9
    assert row["faces_0"] == 0 and row["face_turn"] is None and row["faces_unsure"] is True
    assert row["source"] == "import" and row["scan_dpi"] == 300 and row["photo_w"] > 0
    assert row["outcome"] == "pending" and row["final_rotation"] is None

    app_client.patch(f"/api/photos/{a}", json={"rotation": 180})  # the user turns it
    app_client.patch("/api/photos", json={"ids": [a, b], "status": "ready"})  # b unturned
    assert counts(app_client) == (2, 1, 1, 0, 0)
    by = {r["photo_id"]: r for r in app_client.get(f"{URL}/log.json").json()}
    assert (by[a]["outcome"], by[a]["final_rotation"]) == ("corrected", 180)
    assert (by[b]["outcome"], by[b]["final_rotation"]) == ("accepted", 90)
    app_client.patch(f"/api/photos/{a}", json={"rotation": 90})  # back to the guess
    assert counts(app_client) == (2, 2, 0, 0, 0)

    r = app_client.get(f"{URL}/log.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    lines = list(csv.DictReader(io.StringIO(r.text)))
    assert len(lines) == 2 and lines[0]["v2_270"] == "0.6" and lines[0]["outcome"] == "accepted"

    # a deleted photo keeps its row: "deleted" when it was not settled yet
    (c,) = cut(app_client, data_dir, 1)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        for i in (b, c):  # as a delete does (the API's waits for running render jobs)
            s.delete(s.get_one(Photo, i))
    assert counts(app_client) == (3, 2, 0, 0, 1)
    by = {r["photo_id"]: r for r in app_client.get(f"{URL}/log.json").json()}
    assert by[c]["outcome"] == "deleted" and by[b]["outcome"] == "accepted"
    # off: no new rows, the old ones stay until cleared
    app_client.put(URL, json={"enabled": False})
    cut(app_client, data_dir, 1)
    assert counts(app_client)[0] == 3
    assert app_client.delete(f"{URL}/log").status_code == 204
    assert counts(app_client) == (0, 0, 0, 0, 0)


def test_a_failing_model_never_fails_the_cut(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(bgr: NDArray[np.uint8]) -> None:
        raise RuntimeError("onnxruntime")

    monkeypatch.setattr(imaging, "_probs_v2", broken)
    app_client.put(URL, json={"enabled": True})
    (a,) = cut(app_client, data_dir, 1)
    assert app_client.get(f"/api/photos/{a}").json()["rotation"] == 90  # v1 decided
    (row,) = app_client.get(f"{URL}/log.json").json()
    assert (row["v2_error"], row["v2_0"], row["v2_ms"], row["v1_error"]) == (
        "model_failed", None, None, None,
    )  # fmt: skip
    app_client.put("/api/settings/orientation", json={"choice": "v2"})  # in use and failing
    (b,) = cut(app_client, data_dir, 1)
    assert app_client.get(f"/api/photos/{b}").json()["rotation"] == 90  # v1 stood in


def test_v2_in_use_decides(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_client.put(URL, json={"enabled": True})
    app_client.put("/api/settings/orientation", json={"choice": "v2"})
    (a,) = cut(app_client, data_dir, 1)
    assert app_client.get(f"/api/photos/{a}").json()["rotation"] == 270
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        row = s.scalars(select(OrientationLog)).one()
        assert (row.rotation, row.unsure, row.data["decided_by"]) == (270, True, "choice")
        assert row.data["model_sha256"] == imaging.ORIENT_HEAD_SHA256
        assert row.data["v1_90"] == 0.95  # scored after the commit


def test_log_needs_a_session(anon_client: TestClient) -> None:
    assert anon_client.get(f"{URL}/log.csv").status_code == 401
