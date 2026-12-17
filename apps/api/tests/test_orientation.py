from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_api import imaging, orientation, split
from immascan_api.models import Job, Setting
from numpy.typing import NDArray
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from synthetic import Print
from test_split import add_scan


@pytest.fixture(autouse=True)
def no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IMMASCAN_ORIENTATION", raising=False)


def engine(client: TestClient) -> Engine:
    return client.app.state.engine  # type: ignore[attr-defined,no-any-return]


def v2(monkeypatch: pytest.MonkeyPatch, ready: bool) -> None:
    monkeypatch.setattr(imaging, "v2_ready", lambda: ready)


def runs(monkeypatch: pytest.MonkeyPatch, v1_ms: float, v2_ms: float) -> None:
    """Stand-in timings: measure() returns these instead of running the models."""
    ms = {"v1": v1_ms, "v2": v2_ms}
    monkeypatch.setattr(
        orientation, "measure", lambda m, _=None: orientation.Run(ms=ms[m], correct=9)
    )


def state(client: TestClient) -> dict:  # type: ignore[type-arg]
    r = client.get("/api/settings/orientation")
    assert r.status_code == 200
    return r.json()  # type: ignore[no-any-return]


def test_measure_counts_right_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def upright(bgr: NDArray[np.uint8], model: str | None = None) -> NDArray[np.float32]:
        assert max(bgr.shape[:2]) == 640 and bgr.dtype == np.uint8
        seen.append(model)
        return np.array([1, 0, 0, 0], np.float32)  # always "upright"

    monkeypatch.setattr(imaging, "orientation_probs", upright)
    run = orientation.measure("v2")
    assert run is not None and run.ms >= 0
    assert run.correct == 3  # photos 0, 4 and 8 are not turned (photo i: i % 4 turns)
    assert seen == ["v2"] * 11  # one warm-up, then the ten photos
    monkeypatch.setattr(imaging, "orientation_probs", lambda *_, **__: None)
    assert orientation.measure("v1") is None  # no weights: no numbers


@pytest.mark.parametrize(
    ("v2_ms", "ready", "pick"), [(400, True, "v2"), (1000, True, "v1"), (400, False, "v1")]
)
def test_benchmark_picks_v2_only_under_a_second(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch, v2_ms: float, ready: bool, pick: str
) -> None:
    v2(monkeypatch, ready)
    runs(monkeypatch, 20, v2_ms)
    orientation.orientation_benchmark({})
    s = state(app_client)
    assert s["benchmark"]["pick"] == pick and s["choice"] == "auto" and s["active"] == pick
    assert s["benchmark"]["total"] == 10 and s["benchmark"]["v1"] == {"ms": 20, "correct": 9}
    assert (s["benchmark"]["v2"] is None) == (not ready)
    assert s["v2_ready"] is ready and s["env"] is None


def test_without_benchmark_v1(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    v2(monkeypatch, True)
    s = state(app_client)
    assert s["active"] == "v1" and s["benchmark"] is None


def test_manual_choice_sticks_over_a_new_benchmark(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    v2(monkeypatch, True)
    r = app_client.put("/api/settings/orientation", json={"choice": "v1"})
    assert r.status_code == 200 and r.json()["active"] == "v1"
    runs(monkeypatch, 20, 300)
    orientation.orientation_benchmark({})
    s = state(app_client)
    assert (s["choice"], s["active"], s["benchmark"]["pick"]) == ("v1", "v1", "v2")
    app_client.put("/api/settings/orientation", json={"choice": "auto"})
    assert state(app_client)["active"] == "v2"  # automatic follows the benchmark again


def test_v2_missing(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    v2(monkeypatch, True)
    assert app_client.put("/api/settings/orientation", json={"choice": "v2"}).status_code == 200
    v2(monkeypatch, False)  # its files went away: v1, and v2 cannot be chosen
    assert state(app_client)["active"] == "v1"
    r = app_client.put("/api/settings/orientation", json={"choice": "v2"})
    assert r.status_code == 409 and r.json()["detail"] == "model_not_ready"
    r = app_client.put("/api/settings/orientation", json={"choice": "v3"})
    assert r.status_code == 422


def test_env_wins(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    v2(monkeypatch, True)
    runs(monkeypatch, 20, 300)
    orientation.orientation_benchmark({})
    monkeypatch.setenv("IMMASCAN_ORIENTATION", "v1")
    s = state(app_client)
    assert (s["env"], s["active"], s["benchmark"]["pick"]) == ("v1", "v1", "v2")
    monkeypatch.setenv("IMMASCAN_ORIENTATION", "v2")
    app_client.put("/api/settings/orientation", json={"choice": "v1"})
    assert state(app_client)["active"] == "v2"
    v2(monkeypatch, False)
    assert state(app_client)["active"] == "v1"  # asked for, but not there


def test_first_benchmark_queued_once(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def queued() -> int:
        with Session(engine(app_client)) as s:
            return len(s.scalars(select(Job).where(Job.kind == orientation.KIND)).all())

    assert queued() == 0  # the start-up saw no v2 here (conftest hides the weights)
    v2(monkeypatch, True)
    with Session(engine(app_client)) as s, s.begin():
        s.add(Setting(key=orientation.KIND, value={}))
    orientation.queue_first_benchmark(engine(app_client))
    assert queued() == 0  # a result is stored
    with Session(engine(app_client)) as s, s.begin():
        s.delete(s.get_one(Setting, orientation.KIND))
    orientation.queue_first_benchmark(engine(app_client))
    assert queued() == 1


def test_run_again_is_a_job(app_client: TestClient) -> None:
    r = app_client.post("/api/settings/orientation/benchmark")
    assert r.status_code == 202 and r.json()["kind"] == orientation.KIND


def test_a_cut_uses_the_active_model(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str | None] = []

    def record(bgr: NDArray[np.uint8], model: str | None = None) -> None:
        asked.append(model)

    monkeypatch.setattr(imaging, "orientation_probs", record)
    v2(monkeypatch, True)
    app_client.put("/api/settings/orientation", json={"choice": "v2"})
    scan_id = add_scan(app_client, data_dir, [Print(900, 1100, 1000, 700, seed=3)])
    split.scan_split({"scan_id": scan_id})  # in this process, so the stand-in is used
    assert asked == ["v2"]


V1 = imaging.weights_file(imaging.ORIENT_MODEL)  # before the conftest hides it


@pytest.mark.skipif(V1 is None, reason="orientation model missing: run scripts/dev_models.sh")
def test_v1_finds_the_benchmark_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    assert V1 is not None
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(V1.parent))
    run = orientation.measure("v1")
    assert run is not None and run.correct == 10  # 10/10 when the photos were chosen
