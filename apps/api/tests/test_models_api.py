import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_api import faces, jobs, outbound, runners
from immascan_api.models import FaceEmbedding, FaceSample
from sqlalchemy.orm import Session
from test_faces import FACE, add_photo, engine_of, needs_sface, rows

LAN_IP = "192.168.7.7"  # leak-scan: allow
DIM = 8


class FakeRunner:
    """A runner at one URL; `info` is what /info says, `embed` makes a vector from the crop."""

    def __init__(self) -> None:
        self.info: dict[str, Any] = {
            "id": "fake-embed", "kind": "embed", "licence": "Test-1.0", "ready": True,
            "state": "ready", "threshold": 0.3,
        }  # fmt: skip
        self.up = True
        self.vector: list[float] | None = None
        self.model_id = "fake-embed"
        self.calls = 0
        self.on_embed: Callable[[], None] | None = None

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        if not self.up:
            raise httpx2.ConnectError("down")
        if req.url.path == "/info":
            return httpx2.Response(200, json=self.info)
        assert req.url.path == "/embed" and req.headers["content-type"] == "image/png"
        assert req.content.startswith(b"\x89PNG")
        self.calls += 1
        if self.on_embed:
            self.on_embed()
        vec = self.vector or [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, float(self.calls)]
        body = {"model_id": self.model_id, "dim": len(vec), "vector": vec}
        return httpx2.Response(200, content=json.dumps(body))


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
    fake = FakeRunner()
    monkeypatch.setattr(outbound, "_resolve", lambda host: [LAN_IP])
    monkeypatch.setattr(
        runners, "_client", lambda timeout: httpx2.Client(transport=httpx2.MockTransport(fake))
    )
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)
    return fake


URL = "http://runner:8471"


def register(client: TestClient, url: str = URL) -> Any:
    return client.post("/api/models", json={"url": url})


def test_register_lists_and_probes(app_client: TestClient, runner: FakeRunner) -> None:
    res = register(app_client, URL + "/")
    assert res.status_code == 201
    assert res.json() == {
        "id": "fake-embed", "kind": "embed", "location": "runner", "url": URL,
        "licence": "Test-1.0", "healthy": True, "ready": True, "state": "ready", "active": False,
    }  # fmt: skip
    body = app_client.get("/api/models").json()
    assert [m["id"] for m in body["models"]] == ["yunet-2026may", faces.SFACE_ID, "fake-embed"]
    assert body["embedder"] == faces.SFACE_ID and body["pending"] == 0
    runner.up = False  # down: listed, not healthy
    got = {m["id"]: m for m in app_client.get("/api/models").json()["models"]}
    assert (got["fake-embed"]["healthy"], got["fake-embed"]["ready"]) == (False, False)
    runner.up = True
    runner.info |= {"ready": False, "state": "licence_required"}  # waiting for the licence
    got = {m["id"]: m for m in app_client.get("/api/models").json()["models"]}
    assert (got["fake-embed"]["healthy"], got["fake-embed"]["ready"]) == (True, False)
    assert got["fake-embed"]["state"] == "licence_required"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://runner",
        "http://u:p@runner",
        "http://runner/x",
        "http://runner:99999",
        "",
        "http://runner?x",
    ],
)
def test_register_refuses_bad_urls(app_client: TestClient, runner: FakeRunner, url: str) -> None:
    assert register(app_client, url).json()["detail"] == "invalid_runner_url"


def test_register_refuses_non_lan_hosts(
    app_client: TestClient, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    for addr in ("8.8.8.8", "127.0.0.1", "169.254.169.254"):  # leak-scan: allow
        monkeypatch.setattr(outbound, "_resolve", lambda host, a=addr: [a])
        res = register(app_client)
        assert (res.status_code, res.json()["detail"]) == (422, "invalid_runner_url")


def test_register_errors(app_client: TestClient, runner: FakeRunner) -> None:
    runner.up = False
    assert register(app_client).json()["detail"] == "runner_unreachable"
    runner.up = True
    runner.info["kind"] = "inpaint"
    assert register(app_client).json()["detail"] == "unsupported_model_kind"
    runner.info |= {"kind": "embed", "id": faces.SFACE_ID}
    assert register(app_client).json()["detail"] == "model_exists"
    runner.info |= {"id": "x", "threshold": 7}
    assert register(app_client).json()["detail"] == "runner_invalid_response"
    for bad in ("", "Fake", "a/b", "..", "-x", "a b", "x" * 65, 7):  # ids become paths and keys
        runner.info |= {"id": bad, "threshold": 0.3}
        assert register(app_client).json()["detail"] == "runner_invalid_response", bad


def sample_with_crop(client: TestClient, data: Path) -> str:
    photo_id = add_photo(client, data)
    return str(client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()["sample_id"])


@needs_sface
def test_switching_the_embedder_re_embeds_from_crops_and_keeps_names(
    app_client: TestClient, data_dir: Path, runner: FakeRunner
) -> None:
    sample_id = sample_with_crop(app_client, data_dir)
    person = app_client.post("/api/people", json={"name": "Someone"}).json()["id"]
    face = app_client.get(f"/api/people/{person}/samples")  # none yet
    assert face.json() == []
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(FaceSample, sample_id).person_id = person
    assert app_client.put("/api/settings/embedder", json={"model_id": "nope"}).status_code == 404
    register(app_client)
    runner.info["ready"] = False
    res = app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    assert (res.status_code, res.json()["detail"]) == (409, "model_not_ready")
    runner.info["ready"] = True
    res = app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    assert res.status_code == 202 and res.json()["kind"] == "re_embed"
    again = app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    assert again.json()["id"] == res.json()["id"]  # one waiting job
    body = app_client.get("/api/models").json()
    assert (body["embedder"], body["pending"], body["reembedding"]) == ("fake-embed", 1, True)
    assert app_client.delete("/api/models/fake-embed").json()["detail"] == "model_active"

    faces.re_embed({})
    assert app_client.get("/api/models").json()["pending"] == 0
    vectors = {e.model_id: e for e in rows(app_client, FaceEmbedding)}
    assert set(vectors) == {faces.SFACE_ID, "fake-embed"}  # the old vector stays
    new = np.frombuffer(vectors["fake-embed"].vector, np.float32)
    assert new.shape == (DIM,) and np.linalg.norm(new) == pytest.approx(1)
    [kept] = rows(app_client, FaceSample)
    assert kept.person_id == person  # the name survived the switch


@needs_sface
def test_new_faces_use_the_active_runner_and_its_threshold(
    app_client: TestClient, data_dir: Path, runner: FakeRunner
) -> None:
    register(app_client)
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    sample_id = sample_with_crop(app_client, data_dir)
    [emb] = rows(app_client, FaceEmbedding, FaceEmbedding.sample_id == sample_id)
    assert emb.model_id == "fake-embed"
    with Session(engine_of(app_client)) as s:
        assert faces.threshold(s, "fake-embed") == 0.3  # from /info, not SFace's 0.363
        assert faces.threshold(s, faces.SFACE_ID) == 0.363
        assert faces.threshold(s, "other") == faces.DEFAULT_THRESHOLD


@needs_sface
def test_a_runner_that_is_down_keeps_the_box_and_the_job_fails_cleanly(
    app_client: TestClient, data_dir: Path, runner: FakeRunner
) -> None:
    register(app_client)
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    runner.up = False
    sample_id = sample_with_crop(app_client, data_dir)  # box and crop saved, no vector yet
    assert not rows(app_client, FaceEmbedding)
    with pytest.raises(jobs.JobError, match="runner_unreachable"):
        faces.re_embed({})
    assert [s.id for s in rows(app_client, FaceSample)] == [sample_id]
    runner.up = True
    faces.re_embed({})  # the retry fills the gap
    assert len(rows(app_client, FaceEmbedding)) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"vector": []}, {"vector": [1.0, float("nan")]}, {"vector": [1.0, "x"]},
        {"vector": [1.0] * 5000}, {"dim": 3}, {"model_id": "other"},
    ],
)  # fmt: skip
def test_runner_answers_are_validated(
    app_client: TestClient, runner: FakeRunner, bad: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    good = {"model_id": "fake-embed", "dim": 2, "vector": [1.0, 2.0]}
    reply = {**good, **bad}
    if "vector" in bad and "dim" not in bad:
        reply["dim"] = len(bad["vector"])
    answer = httpx2.Response(200, content=json.dumps(reply))
    transport = httpx2.MockTransport(lambda _: answer)
    monkeypatch.setattr(runners, "_client", lambda timeout: httpx2.Client(transport=transport))
    with pytest.raises(runners.RunnerError, match=r"embedding_invalid|runner_invalid_response"):
        runners.embed(URL, "fake-embed", np.zeros((112, 112, 3), np.uint8))


@needs_sface
def test_removing_a_runner_keeps_its_vectors(
    app_client: TestClient, data_dir: Path, runner: FakeRunner
) -> None:
    register(app_client)
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    sample_with_crop(app_client, data_dir)
    app_client.put("/api/settings/embedder", json={"model_id": faces.SFACE_ID})
    faces.re_embed({})  # back on SFace: the crop gets its SFace vector too
    assert app_client.delete("/api/models/fake-embed").status_code == 204
    assert app_client.delete("/api/models/fake-embed").status_code == 404
    assert app_client.delete(f"/api/models/{faces.SFACE_ID}").status_code == 404
    assert {e.model_id for e in rows(app_client, FaceEmbedding)} == {"fake-embed", faces.SFACE_ID}


@needs_sface
def test_a_lost_crop_does_not_keep_pending_above_zero(
    app_client: TestClient, data_dir: Path, runner: FakeRunner
) -> None:
    sample_id = sample_with_crop(app_client, data_dir)
    register(app_client)
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    assert app_client.get("/api/models").json()["pending"] == 1
    (data_dir / "faces" / f"{sample_id}.png").unlink()
    body = app_client.get("/api/models").json()
    assert body["pending"] == 0  # nothing the job could still do


def test_a_compose_service_name_on_the_docker_network_is_accepted(
    app_client: TestClient, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """README, model runner: the runner is http://model-insightface:8471, a name that resolves to a
    172.16/12 address on the compose network. Public, loopback and metadata addresses stay out."""
    seen: list[str] = []

    def resolve(host: str) -> list[str]:
        seen.append(host)
        return ["172.18.0.3"]  # leak-scan: allow

    monkeypatch.setattr(outbound, "_resolve", resolve)
    assert register(app_client, "http://model-insightface:8471").status_code == 201
    assert "model-insightface" in seen
    for bad in ("8.8.8.8", "127.0.0.1", "169.254.169.254"):  # leak-scan: allow
        monkeypatch.setattr(outbound, "_resolve", lambda host, bad=bad: [bad])
        res = register(app_client, "http://elsewhere:8471")
        assert (res.status_code, res.json()["detail"]) == (422, "invalid_runner_url")


@needs_sface
def test_re_embed_holds_no_write_lock_while_asking_the_runner(
    app_client: TestClient, data_dir: Path, runner: FakeRunner
) -> None:
    """Each vector commits on its own: a slow runner never keeps the DB locked for the API or
    the other dispatcher (whose beat would stall)."""
    for _ in range(3):
        sample_with_crop(app_client, data_dir)  # SFace vectors
    register(app_client)
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    locked: list[int] = []

    def try_write() -> None:
        con = sqlite3.connect(data_dir / "immascan.db", timeout=0)
        try:
            con.execute("BEGIN IMMEDIATE")
            con.rollback()
        except sqlite3.OperationalError:
            locked.append(runner.calls)
        finally:
            con.close()

    runner.on_embed = try_write
    faces.re_embed({})
    assert runner.calls == 3 and locked == []
