import hashlib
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
from immascan_api.models import FaceEmbedding, FaceSample, Job, JobStatus, Model, PhotoFace, Setting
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
        self.accepts: list[tuple[str | None, Any]] = []  # (Authorization header, body)
        self.accept_status = 200
        self.token = "tok"  # what is in its volume; an impostor has another
        self.impostors: set[str] = set()  # addresses where another host answers (no token)
        self.replay: str | None = None  # a proof captured earlier, sent whatever the nonce
        self.seen: list[str] = []  # every request, URL and headers: the token must never be in it

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        if not self.up:
            raise httpx2.ConnectError("down")
        self.seen.append(f"{req.url} {dict(req.headers)} {req.content!r}")
        if req.url.path == "/prove":
            nonce, token = req.url.params["nonce"], self.token
            if req.url.host in self.impostors:
                token = "an impostor's guess"
            proof = self.replay or runners.sign(token, f"prove:{nonce}")
            return httpx2.Response(200, json={"proof": proof})
        if req.url.path == "/info":
            if req.url.host in self.impostors:
                return httpx2.Response(200, json=self.info | {"id": "impostor"})
            return httpx2.Response(200, json=self.info)
        if req.url.path in ("/select", "/remove"):
            body = json.loads(req.content)
            want = runners.sign(self.token, f"{req.url.path[1:]}:{body['model']}")
            if req.headers.get("authorization") != f"ImmaScan {want}":
                return httpx2.Response(401, json={"detail": "unauthorized"})
            if self.info.get("state") == "downloading":
                return httpx2.Response(409, json={"detail": "runner_busy"})
            if req.url.path == "/select":
                self.info |= {"id": body["model"], "state": "downloading", "ready": False}
                self.model_id = body["model"]
            else:
                self.info |= {"state": "licence_required", "ready": False}
            return httpx2.Response(200, json=self.info)
        if req.url.path == "/accept":
            body = json.loads(req.content)
            self.accepts.append((req.headers.get("authorization"), body))
            want = runners.sign(self.token, f"accept:{body['model']}:{body['licence_sha256']}")
            if req.headers.get("authorization") != f"ImmaScan {want}":
                return httpx2.Response(401, json={"detail": "unauthorized"})
            if self.accept_status != 200:
                return httpx2.Response(self.accept_status, json={"detail": "licence_changed"})
            self.info |= {"state": "downloading", "ready": False}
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
        "licence_text": None, "licence_url": None, "licence_sha256": None,
        "error": None, "progress": None, "packs": [], "compose": False, "accepted": None,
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
    app_client: TestClient, data_dir: Path, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each vector commits on its own: a slow runner never keeps the DB locked for the API or
    the other dispatcher (whose beat would stall). Progress is reported between items."""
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
    seen: list[float] = []
    monkeypatch.setattr(jobs, "report", lambda _p, f: seen.append(f) or True)
    faces.re_embed({})
    assert runner.calls == 3 and locked == [] and seen == [1 / 3, 2 / 3]


TEXT = "Non-commercial research only."
LICENCE = {
    "licence_text": TEXT, "licence_sha256": hashlib.sha256(TEXT.encode()).hexdigest(),
    "licence_url": "https://example.org/licence#v1",
}  # fmt: skip


def test_the_default_runner_is_filled_in_when_it_answers(
    app_client: TestClient, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("IMMASCAN_MODEL_RUNNER", "http://model-insightface:8471")
    (tmp_path / "runner-token").write_text("tok")
    monkeypatch.setenv("IMMASCAN_MODEL_RUNNER_TOKEN", str(tmp_path / "runner-token"))
    runner.up = False  # turned off in compose: nothing is added
    assert [m["id"] for m in app_client.get("/api/models").json()["models"]][-1] == faces.SFACE_ID
    runner.up = True
    got = app_client.get("/api/models").json()["models"][-1]
    assert (got["id"], got["url"], got["healthy"]) == (
        "fake-embed", "http://model-insightface:8471", True
    )  # fmt: skip
    assert len(app_client.get("/api/models").json()["models"]) == 3  # once


def test_the_default_runner_never_takes_over_a_registered_id(
    app_client: TestClient, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    register(app_client)  # the same model on another host
    monkeypatch.setenv("IMMASCAN_MODEL_RUNNER", "http://model-insightface:8471")
    [got] = [m for m in app_client.get("/api/models").json()["models"] if m["id"] == "fake-embed"]
    assert got["url"] == URL


DEFAULT = "http://model-insightface:8471"
BODY = {"licence_sha256": LICENCE["licence_sha256"]}


@pytest.fixture
def compose_runner(
    runner: FakeRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> FakeRunner:
    """The runner from the compose file: its address is the default and its volume (mounted
    read-only in the core) holds the token."""
    (tmp_path / "runner-token").write_text("tok\n")
    monkeypatch.setenv("IMMASCAN_MODEL_RUNNER", DEFAULT)
    monkeypatch.setenv("IMMASCAN_MODEL_RUNNER_TOKEN", str(tmp_path / "runner-token"))
    runner.info |= LICENCE | {"ready": False, "state": "licence_required"}
    return runner


def test_accept_and_download(app_client: TestClient, compose_runner: FakeRunner) -> None:
    got = {m["id"]: m for m in app_client.get("/api/models").json()["models"]}["fake-embed"]
    assert {k: got[k] for k in LICENCE} == LICENCE  # the text, its source and hash, for the UI
    res = app_client.post("/api/models/fake-embed/accept", json=BODY)
    assert res.status_code == 200 and res.json()["state"] == "downloading"
    [(signed, body)] = compose_runner.accepts
    assert body == {"model": "fake-embed"} | BODY and signed and signed.startswith("ImmaScan ")
    assert not any("tok" in seen for seen in compose_runner.seen)  # never the token itself


def test_an_impostor_at_the_default_name_is_not_added_and_gets_no_token(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    """The runner is off and the LAN's DNS answers for its name: the host there has no token."""
    compose_runner.token = "not the one in the volume"
    body = app_client.get("/api/models").json()
    assert body["default_runner"] == "runner_unverified"
    assert "fake-embed" not in [m["id"] for m in body["models"]]
    assert not any("tok" in seen.replace(compose_runner.token, "") for seen in compose_runner.seen)
    assert app_client.post("/api/models/fake-embed/accept", json=BODY).status_code == 404


def test_without_the_token_file_the_default_runner_is_not_added(
    app_client: TestClient, compose_runner: FakeRunner, tmp_path: Path
) -> None:
    (tmp_path / "runner-token").unlink()  # e.g. the volume is not mounted in the core
    body = app_client.get("/api/models").json()
    assert body["default_runner"] == "runner_key_missing" and len(body["models"]) == 2


def test_a_hand_registered_default_runner_without_the_key_is_never_silent(
    app_client: TestClient, compose_runner: FakeRunner, tmp_path: Path
) -> None:
    """The old README: the runner block in compose.override.yaml (its own bind mount) and the
    address typed in Settings. The app has no key for it now: the page says so."""
    (tmp_path / "runner-token").unlink()
    with Session(engine_of(app_client)) as s, s.begin():  # typed in before m19
        s.add(Model(id="fake-embed", kind="embed", location="runner", url=DEFAULT))
    res = register(app_client, DEFAULT)  # typing it again now goes through the proof
    assert (res.status_code, res.json()["detail"]) == (502, "runner_key_missing")
    body = app_client.get("/api/models").json()
    assert body["default_runner"] == "runner_key_missing"
    assert [m["url"] for m in body["models"]][-1] == DEFAULT


@needs_sface
def test_a_face_job_without_the_key_keeps_its_boxes_and_fails_visibly(
    app_client: TestClient, data_dir: Path, compose_runner: FakeRunner, tmp_path: Path
) -> None:
    compose_runner.info |= {"ready": True, "state": "ready"}
    app_client.get("/api/models")
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    (tmp_path / "runner-token").unlink()  # e.g. the old override block after an update
    photo_id = add_photo(app_client, data_dir)
    with pytest.raises(jobs.JobError, match="runner_key_missing"):
        faces.photo_faces({"photo_id": photo_id})
    assert len(rows(app_client, PhotoFace)) == 1  # the box is saved, its crop sent nowhere
    assert compose_runner.calls == 0
    with pytest.raises(jobs.JobError, match="runner_key_missing"):
        faces.re_embed({})


def test_accept_needs_a_session_and_the_header(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    app_client.get("/api/models")  # registers the compose runner
    anon = TestClient(app_client.app, headers={"X-ImmaScan": "1"})  # no session cookie
    assert anon.post("/api/models/fake-embed/accept", json=BODY).status_code == 401
    res = app_client.post("/api/models/fake-embed/accept", json=BODY, headers={"X-ImmaScan": "0"})
    assert (res.status_code, res.json()["detail"]) == (403, "csrf_header_missing")
    assert compose_runner.accepts == []


def test_only_the_compose_runner_gets_a_signed_accept(
    app_client: TestClient, compose_runner: FakeRunner, tmp_path: Path
) -> None:
    register(app_client)  # the same kind of runner at an address the user typed
    res = app_client.post("/api/models/fake-embed/accept", json=BODY)
    assert (res.status_code, res.json()["detail"]) == (502, "runner_unauthorized")
    assert compose_runner.accepts == [(None, {"model": "fake-embed"} | BODY)]  # not signed


def test_accept_without_the_token_file(
    app_client: TestClient, compose_runner: FakeRunner, tmp_path: Path
) -> None:
    app_client.get("/api/models")
    (tmp_path / "runner-token").unlink()  # gone after it was registered
    res = app_client.post("/api/models/fake-embed/accept", json=BODY)
    assert (res.status_code, res.json()["detail"]) == (502, "runner_key_missing")
    assert compose_runner.accepts == []  # nothing sent: the runner could not be proved


def test_accept_errors(app_client: TestClient, compose_runner: FakeRunner) -> None:
    assert app_client.post("/api/models/fake-embed/accept", json=BODY).status_code == 404
    assert app_client.post(f"/api/models/{faces.SFACE_ID}/accept", json=BODY).status_code == 404
    bad = app_client.post("/api/models/x/accept", json={"licence_sha256": "zz"})
    assert bad.status_code == 422
    app_client.get("/api/models")
    compose_runner.accept_status = 409  # the runner now has another text than the one shown
    res = app_client.post("/api/models/fake-embed/accept", json=BODY)
    assert (res.status_code, res.json()["detail"]) == (409, "licence_changed")
    compose_runner.up = False
    res = app_client.post("/api/models/fake-embed/accept", json=BODY)
    assert (res.status_code, res.json()["detail"]) == (502, "runner_unreachable")


BOTH = ("licence_text", "licence_sha256")  # one without the other is never shown


@pytest.mark.parametrize(
    ("bad", "dropped"),
    [
        ({"licence_url": "javascript:alert(1)"}, ("licence_url",)),
        ({"licence_url": "http://example.org/x"}, ("licence_url",)),
        ({"licence_url": "https://x y"}, ("licence_url",)),
        ({"licence_sha256": "zz"}, BOTH), ({"licence_text": 7}, BOTH),
        ({"licence_sha256": "b" * 64}, BOTH),  # a hash that is not the text's: accept other text
        ({"licence_text": "x" * 20_001}, BOTH),
        ({"licence_text": "x" * 20_001,
          "licence_sha256": hashlib.sha256(b"x" * 20_001).hexdigest()}, ("licence_text",)),
    ],
)  # fmt: skip
def test_licence_fields_from_a_runner_are_checked(
    app_client: TestClient, runner: FakeRunner, bad: dict[str, Any], dropped: tuple[str, ...]
) -> None:
    runner.info |= LICENCE | bad
    got = register(app_client).json()
    assert all(got[k] is None for k in dropped)
    assert all(got[k] == v for k, v in (LICENCE | bad).items() if k not in dropped)


@needs_sface
def test_the_compose_runner_proves_itself_again_before_each_batch_of_crops(
    app_client: TestClient, data_dir: Path, compose_runner: FakeRunner
) -> None:
    compose_runner.info |= {"ready": True, "state": "ready"}
    app_client.get("/api/models")  # registered after its proof
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    faces.re_embed({})
    sample_with_crop(app_client, data_dir)  # one request: proof, then the crop
    assert compose_runner.calls == 1
    proofs = sum("/prove" in seen for seen in compose_runner.seen)
    compose_runner.token = "another host now answers on that name"
    sample_with_crop(app_client, data_dir)  # box and crop kept, nothing sent
    with pytest.raises(jobs.JobError, match="runner_unverified"):
        faces.re_embed({})
    assert compose_runner.calls == 1  # no crop left after the failed proofs
    assert sum("/prove" in seen for seen in compose_runner.seen) == proofs + 2
    compose_runner.token = "tok"
    faces.re_embed({})  # the real runner is back: one proof for the whole job
    assert compose_runner.calls == 2


def test_a_failed_call_mid_batch_means_a_new_proof_before_the_next_crop(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    compose_runner.info |= {"ready": True, "state": "ready"}
    app_client.get("/api/models")
    proofs = lambda: sum("/prove" in seen for seen in compose_runner.seen)  # noqa: E731
    crop = np.zeros((112, 112, 3), np.uint8)
    with Session(engine_of(app_client)) as s:  # one batch, e.g. the faces of one photo
        faces.embed(s, "fake-embed", crop)
        faces.embed(s, "fake-embed", crop)
        assert (proofs(), compose_runner.calls) == (2, 2)  # registration + this batch
        compose_runner.up = False
        with pytest.raises(faces.EmbedError, match="runner_unreachable"):
            faces.embed(s, "fake-embed", crop)
        compose_runner.up = True
        compose_runner.token = "another host"  # whoever answers now must prove itself
        with pytest.raises(faces.EmbedError, match="runner_unverified"):
            faces.embed(s, "fake-embed", crop)
        assert (proofs(), compose_runner.calls) == (3, 2)  # proved again; no crop sent
    with Session(engine_of(app_client)) as s:  # a new batch never inherits a proof
        compose_runner.token = "tok"
        faces.embed(s, "fake-embed", crop)
        assert (proofs(), compose_runner.calls) == (4, 3)


def test_a_replayed_proof_is_refused(app_client: TestClient, compose_runner: FakeRunner) -> None:
    compose_runner.replay = runners.sign("tok", f"prove:{'0' * 32}")  # right key, old nonce
    assert app_client.get("/api/models").json()["default_runner"] == "runner_unverified"


def test_crops_go_to_the_address_that_proved_itself(
    app_client: TestClient, compose_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name is pinned once per check: proof at address A, then DNS answers B (the runner
    went down, the LAN's DNS has that name): B must prove itself before any crop goes there."""
    compose_runner.info |= {"ready": True, "state": "ready"}
    app_client.get("/api/models")
    crop = np.zeros((112, 112, 3), np.uint8)
    other = "192.168.7.8"  # leak-scan: allow
    compose_runner.impostors.add(other)
    with Session(engine_of(app_client)) as s:
        faces.embed(s, "fake-embed", crop)  # proved at A, sent to A
        monkeypatch.setattr(outbound, "_resolve", lambda host: [other])
        with pytest.raises(faces.EmbedError, match="runner_unverified"):
            faces.embed(s, "fake-embed", crop)
    assert compose_runner.calls == 1
    embeds = [seen for seen in compose_runner.seen if "/embed" in seen]
    assert len(embeds) == 1 and LAN_IP in embeds[0]


def test_a_failed_proof_of_a_registered_default_runner_shows(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    app_client.get("/api/models")  # registered after its proof
    compose_runner.token = "something else answers there now"
    assert app_client.get("/api/models").json()["default_runner"] == "runner_unverified"
    compose_runner.up = False  # turned off: nothing to say
    assert app_client.get("/api/models").json()["default_runner"] is None


def test_the_default_address_compares_whatever_its_case(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    assert runners.normalize_url("HTTP://Model-InsightFace:8471/") == DEFAULT
    assert register(app_client, "http://MODEL-insightface:8471").json()["url"] == DEFAULT
    res = app_client.post("/api/models/fake-embed/accept", json=BODY)
    assert res.status_code == 200  # recognised as the compose runner: the request is signed


def test_status_progress_and_packs_pass_through(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    compose_runner.info |= {"state": "downloading", "progress": 0.25, "packs": ["fake-embed",
                            "fake-embed-s"], "error": None}  # fmt: skip
    [got] = [m for m in app_client.get("/api/models").json()["models"] if m["id"] == "fake-embed"]
    assert (got["state"], got["progress"], got["packs"], got["compose"]) == (
        "downloading", 0.25, ["fake-embed", "fake-embed-s"], True
    )  # fmt: skip
    assert got["accepted"] is None  # this runner does not say
    compose_runner.info["accepted"] = True
    [got] = [m for m in app_client.get("/api/models").json()["models"] if m["id"] == "fake-embed"]
    assert got["accepted"] is True
    compose_runner.info |= {"state": "error", "progress": 7, "error": "checksum_mismatch",
                            "packs": ["ok", "Not An Id", 3]}  # fmt: skip
    [got] = [m for m in app_client.get("/api/models").json()["models"] if m["id"] == "fake-embed"]
    assert (got["error"], got["progress"], got["packs"]) == ("checksum_mismatch", None, ["ok"])
    compose_runner.info["error"] = "A sentence, not a code"
    [got] = [m for m in app_client.get("/api/models").json()["models"] if m["id"] == "fake-embed"]
    assert got["error"] is None


@needs_sface
def test_switching_the_pack_keeps_vectors_and_re_embeds_once_ready(
    app_client: TestClient, data_dir: Path, compose_runner: FakeRunner
) -> None:
    compose_runner.info |= {"ready": True, "state": "ready", "packs": ["fake-embed", "fake-s"]}
    app_client.get("/api/models")
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    faces.re_embed({})
    with Session(engine_of(app_client)) as s, s.begin():  # the dispatcher is off in these tests
        s.query(Job).update({Job.status: JobStatus.DONE})
    sample_with_crop(app_client, data_dir)  # a vector from fake-embed
    res = app_client.put("/api/models/fake-embed/pack", json={"model_id": "fake-s"})
    assert res.status_code == 200 and (res.json()["id"], res.json()["state"]) == (
        "fake-s", "downloading"
    )  # fmt: skip
    body = app_client.get("/api/models").json()
    assert body["embedder"] == "fake-s" and not body["reembedding"]  # waits for the download
    assert [m["id"] for m in body["models"]][-1] == "fake-s"
    compose_runner.info |= {"state": "ready", "ready": True}
    body = app_client.get("/api/models").json()
    assert body["reembedding"] and body["pending"] == 1
    faces.re_embed({})
    vectors = {e.model_id for e in rows(app_client, FaceEmbedding)}
    assert vectors == {"fake-embed", "fake-s"}  # the old pack's vector stays, the new one added
    assert _flag(app_client) is None  # consumed
    _finish_jobs(app_client)
    app_client.get("/api/models")
    assert _queued(app_client) == 0  # queued once, not at every listing


def test_pack_switch_errors(app_client: TestClient, compose_runner: FakeRunner) -> None:
    body = {"model_id": "fake-s"}
    assert app_client.put("/api/models/fake-embed/pack", json=body).status_code == 404
    app_client.get("/api/models")
    compose_runner.info["state"] = "downloading"
    res = app_client.put("/api/models/fake-embed/pack", json=body)
    assert (res.status_code, res.json()["detail"]) == (409, "runner_busy")
    bad = app_client.put("/api/models/fake-embed/pack", json={"model_id": "../x"})
    assert bad.status_code == 422


def test_a_runner_that_changed_pack_by_itself_is_re_keyed(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    """E.g. IMMASCAN_MODEL was dropped from compose and the Pi now runs its default pack."""
    app_client.get("/api/models")
    compose_runner.info["id"] = compose_runner.model_id = "fake-s"
    ids = [m["id"] for m in app_client.get("/api/models").json()["models"]]
    assert ids[-1] == "fake-s" and "fake-embed" not in ids


def test_remove_weights(app_client: TestClient, compose_runner: FakeRunner) -> None:
    compose_runner.info |= {"ready": True, "state": "ready"}
    app_client.get("/api/models")
    app_client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    res = app_client.delete("/api/models/fake-embed/weights")
    assert (res.status_code, res.json()["detail"]) == (409, "model_active")
    app_client.put("/api/settings/embedder", json={"model_id": faces.SFACE_ID})
    res = app_client.delete("/api/models/fake-embed/weights")
    assert res.status_code == 200 and res.json()["state"] == "licence_required"
    assert app_client.delete("/api/models/nope/weights").status_code == 404


def test_after_the_proof_the_runner_is_read_at_the_address_that_proved_itself(
    app_client: TestClient, compose_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DNS answers A for the first look and the proof, then B: what gets registered (and
    re-keyed) comes from A, never from whatever answers at B."""
    other = "192.168.7.8"  # leak-scan: allow
    compose_runner.impostors.add(other)
    answers = iter([LAN_IP, LAN_IP])
    monkeypatch.setattr(outbound, "_resolve", lambda host: [next(answers, other)])
    ids = [m["id"] for m in app_client.get("/api/models").json()["models"]]
    assert "fake-embed" in ids and "impostor" not in ids
    answers = iter([LAN_IP])  # registered: the status check proves at A, then B answers
    compose_runner.info["id"] = compose_runner.model_id = "fake-s"  # A switched pack
    ids = [m["id"] for m in app_client.get("/api/models").json()["models"]]
    assert "fake-s" in ids and "impostor" not in ids
    # the status read (and its threshold) never came from B either: B only got challenges
    assert not any(other in seen and "/info" in seen for seen in compose_runner.seen)


def _finish_jobs(client: TestClient) -> None:
    """What the dispatcher (off in these tests) does once the queued jobs ran."""
    with Session(engine_of(client)) as s, s.begin():
        s.query(Job).update({Job.status: JobStatus.DONE})


def _flag(client: TestClient) -> Any:
    with Session(engine_of(client)) as s:
        return s.get(Setting, faces.REEMBED_WHEN_READY)


def _queued(client: TestClient) -> int:
    return len(rows(client, Job, Job.kind == "re_embed", Job.status == JobStatus.QUEUED))


def _ready_and_active(client: TestClient, runner: FakeRunner) -> None:
    runner.info |= {"ready": True, "state": "ready", "packs": ["fake-embed", "fake-s"]}
    client.get("/api/models")
    client.put("/api/settings/embedder", json={"model_id": "fake-embed"})
    with Session(engine_of(client)) as s, s.begin():  # the dispatcher is off in these tests
        s.query(Job).update({Job.status: JobStatus.DONE})


@needs_sface
def test_a_pack_changed_by_the_runner_is_followed_by_the_next_face_batch(
    app_client: TestClient, data_dir: Path, compose_runner: FakeRunner
) -> None:
    """No Models page involved: the first face batch after the change notices it, re-keys the
    runner, switches the embedder and queues one re-embed; no crop goes out as the old pack."""
    _ready_and_active(app_client, compose_runner)
    compose_runner.info["id"] = compose_runner.model_id = "fake-s"  # e.g. IMMASCAN_MODEL dropped
    sample_with_crop(app_client, data_dir)  # one batch (a request)
    assert compose_runner.calls == 0  # the crop was not embedded under fake-embed's id
    assert [r.id for r in rows(app_client, Model)] == ["fake-s"]
    with Session(engine_of(app_client)) as s:
        assert faces.active_model(s) == "fake-s"
    assert _queued(app_client) == 1 and _flag(app_client) is None
    with Session(engine_of(app_client)) as s:
        assert faces.threshold(s, "fake-s") == 0.3  # the new pack's own, not the default
    _finish_jobs(app_client)
    sample_with_crop(app_client, data_dir)  # the next batch embeds with the new pack
    assert compose_runner.calls == 1 and _queued(app_client) == 0  # never twice
    assert {e.model_id for e in rows(app_client, FaceEmbedding)} == {"fake-s"}


@needs_sface
def test_a_pack_still_downloading_is_re_embedded_by_the_first_batch_once_ready(
    app_client: TestClient, data_dir: Path, compose_runner: FakeRunner
) -> None:
    _ready_and_active(app_client, compose_runner)
    compose_runner.info |= {"id": "fake-s", "state": "downloading", "ready": False}
    compose_runner.model_id = "fake-s"
    sample_with_crop(app_client, data_dir)
    assert _queued(app_client) == 0  # nothing to re-embed with yet
    compose_runner.info |= {"state": "ready", "ready": True}
    assert _flag(app_client) is not None  # waiting for the download
    sample_with_crop(app_client, data_dir)  # the first face batch after the download: queued
    assert _queued(app_client) == 1 and _flag(app_client) is None
    _finish_jobs(app_client)
    sample_with_crop(app_client, data_dir)
    assert _queued(app_client) == 0


def test_the_app_follows_the_runner_pack_at_start(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    _ready_and_active(app_client, compose_runner)
    compose_runner.info["id"] = compose_runner.model_id = "fake-s"
    faces.follow_compose_runner(engine_of(app_client), tries=1, wait=0)  # what the start runs
    assert [r.id for r in rows(app_client, Model)] == ["fake-s"] and _queued(app_client) == 1
    _finish_jobs(app_client)
    faces.follow_compose_runner(engine_of(app_client), tries=1, wait=0)
    assert _queued(app_client) == 0 and _flag(app_client) is None


def test_two_follows_at_once_re_key_the_runner_once(
    app_client: TestClient, compose_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A face batch and a Models page load notice the same pack change together: the other one
    re-keys while this one reads the runner; this one then follows that, no error, one re-embed."""
    _ready_and_active(app_client, compose_runner)
    compose_runner.info["id"] = compose_runner.model_id = "fake-s"
    engine, info = engine_of(app_client), runners.info

    def racing_info(url: str, dev: Any = None) -> dict[str, Any]:
        monkeypatch.setattr(runners, "info", info)  # the other one runs once, inside this read
        with Session(engine) as other:
            faces.follow_runner(other, other.get(Model, "fake-embed"), None)  # type: ignore[arg-type]
            other.commit()
        return info(url, dev)

    with Session(engine) as s:
        row = s.get(Model, "fake-embed")
        assert row is not None
        monkeypatch.setattr(runners, "info", racing_info)
        assert faces.follow_runner(s, row, None).id == "fake-s"
        s.commit()
    assert [r.id for r in rows(app_client, Model)] == ["fake-s"] and _queued(app_client) == 1
    with Session(engine) as s:
        assert faces.active_model(s) == "fake-s"
        faces.follow_runner(s, s.get_one(Model, "fake-s"), None)  # unchanged: writes nothing
        assert not s.connection().connection.dbapi_connection.in_transaction  # type: ignore[union-attr]


def test_typing_the_compose_runner_address_goes_through_its_proof(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    compose_runner.token = "an impostor answers on that name"
    res = register(app_client, DEFAULT)
    assert (res.status_code, res.json()["detail"]) == (502, "runner_unverified")
    assert [m["id"] for m in app_client.get("/api/models").json()["models"]][-1] == faces.SFACE_ID
    compose_runner.token = "tok"
    res = register(app_client, "http://Model-InsightFace:8471")
    assert res.status_code == 201 and (res.json()["id"], res.json()["compose"]) == (
        "fake-embed", True
    )  # fmt: skip


def test_a_pack_whose_id_is_registered_elsewhere_is_never_silent(
    app_client: TestClient, compose_runner: FakeRunner
) -> None:
    _ready_and_active(app_client, compose_runner)
    with Session(engine_of(app_client)) as s, s.begin():  # the same pack on another host
        s.add(Model(id="fake-s", kind="embed", location="runner", url="http://elsewhere:8471"))
    compose_runner.info["id"] = compose_runner.model_id = "fake-s"
    assert app_client.get("/api/models").json()["default_runner"] == "runner_pack_taken"
    told = pytest.raises(faces.EmbedError, match="runner_pack_taken")
    with Session(engine_of(app_client)) as s, told:  # a face batch: told, and no crop goes out
        faces.embed(s, "fake-embed", np.zeros((112, 112, 3), np.uint8))
    assert compose_runner.calls == 0
    assert {r.id: r.url for r in rows(app_client, Model)}["fake-s"] == "http://elsewhere:8471"


@pytest.mark.parametrize(
    "url",
    [
        "http://Model-Runner:8000",
        "http://model-runner.:8000",
        "http://model-runner:9000",
        "http://model-runner\u3002:8000",  # an ideographic full stop resolves like a dot
    ],
)
def test_every_spelling_of_the_default_name_must_prove_itself(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """A row stored before m19 lowercased hosts, or with a trailing dot or another port, still
    names the compose runner (LAN DNS may answer for it): no crop without the proof."""
    monkeypatch.setattr(runners, "default_url", lambda: "http://model-runner:8000")
    monkeypatch.setattr(runners, "compose_token", lambda: None)
    with pytest.raises(runners.RunnerError, match="runner_key_missing"):
        runners.check(url, {})
    assert runners.is_compose(url)  # so accept, pack switch and remove are signed for it too
    assert runners.check("http://192.168.7.9:8000", {}) is None  # leak-scan: allow
