import hashlib
import io
import json
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_model_runner.main import Runner, create_app, download, sha256_of, sign
from immascan_model_runner.registry import REGISTRY, Entry, default_model
from PIL import Image

WEIGHTS = b"fake weights, not an onnx file"
ENTRY = Entry(
    id="fake-embed", kind="embed", url="https://example.invalid/m.onnx",  # leak-scan: allow
    sha256=hashlib.sha256(WEIGHTS).hexdigest(), size=len(WEIGHTS), licence="NC-test",
    licence_url="https://example.invalid/licence", non_commercial=True, size_px=112, dim=4,
    threshold=0.3, licence_text="Non-commercial research only.\n\nUpstream words.",
)  # fmt: skip
LICENCE_SHA = hashlib.sha256(ENTRY.licence_text.encode()).hexdigest()


def auth(models: Path, model: str = "fake-embed", sha: str = LICENCE_SHA) -> dict[str, str]:
    token = (models / "runner-token").read_text()
    return {"Authorization": f"ImmaScan {sign(token, f'accept:{model}:{sha}')}"}


class FakeSession:
    def get_inputs(self) -> list[Any]:
        return [type("I", (), {"name": "input.1"})()]

    def run(self, _: Any, feeds: dict[str, Any]) -> list[Any]:
        blob = feeds["input.1"]
        assert blob.shape == (1, 3, 112, 112) and blob.dtype == np.float32
        # the red channel's value at the top-left pixel tells which preprocessing was applied
        return [np.array([[blob[0, 0, 0, 0], blob[0, 1, 0, 0], blob[0, 2, 0, 0], 1.0]], np.float32)]


class Spy:
    def __init__(self, data: bytes = WEIGHTS) -> None:
        self.calls: list[str] = []
        self.data = data

    def __call__(self, url: str, dest: Path, limit: int) -> None:
        self.calls.append(url)
        dest.write_bytes(self.data)


@pytest.fixture
def models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("IMMASCAN_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("IMMASCAN_MODEL", "fake-embed")
    monkeypatch.delenv("IMMASCAN_ACCEPT_LICENCE", raising=False)
    return tmp_path


def start(spy: Spy) -> tuple[TestClient, Runner]:
    app = create_app({ENTRY.id: ENTRY}, fetch=spy, load=lambda p: FakeSession())
    runner: Runner = app.state.runner
    runner.prepare()  # what the start-up thread does
    return TestClient(app), runner


def png(colour: tuple[int, int, int], size: int = 112) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (size, size), colour).save(buf, "PNG")
    return buf.getvalue()


def test_health_and_unknown_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_MODEL", "demo")
    c = TestClient(create_app())
    assert c.get("/health").json() == {"status": "ok"}
    body = c.get("/info").json()
    assert (body["id"], body["ready"], body["state"], body["error"]) == (
        "demo",
        False,
        "error",
        "unknown_model",
    )
    assert c.post("/embed", content=png((0, 0, 0))).status_code == 404


def test_registry_entry_for_insightface_is_pinned_and_marked_non_commercial() -> None:
    e = REGISTRY["insightface-buffalo_l"]
    assert e.non_commercial and e.kind == "embed" and len(e.sha256) == 64
    assert (
        e.url.startswith("https://")
        and "/resolve/" in e.url
        and "main" not in e.url.split("/resolve/")[1].split("/")[0]
    )


def test_no_download_without_the_licence(models: Path) -> None:
    spy = Spy()
    c, _ = start(spy)
    assert spy.calls == []  # zero download calls
    body = c.get("/info").json()
    assert (body["state"], body["ready"], body["licence"]) == ("licence_required", False, "NC-test")
    assert body["licence_url"] and body["non_commercial"] is True
    assert c.post("/embed", content=png((0, 0, 0))).status_code == 503
    assert not (models / "fake-embed").exists()


def test_download_after_accepting_the_licence(
    models: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")
    spy = Spy()
    c, runner = start(spy)
    assert spy.calls == [ENTRY.url] and runner.ready
    assert sha256_of(models / "fake-embed" / "model.onnx") == ENTRY.sha256
    assert not list((models / "fake-embed").glob("*.part"))
    c2, _ = start(Spy())  # next start: the verified file is used, nothing is fetched again
    assert c2.get("/info").json()["ready"] is True
    assert c.get("/info").json()["input"] == {"size": 112, "dim": 4}


def test_a_bad_checksum_removes_the_file(models: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")
    c, runner = start(Spy(b"tampered"))
    assert not runner.ready and c.get("/info").json()["error"] == "checksum_mismatch"
    assert not list((models / "fake-embed").glob("*"))


def test_a_damaged_file_on_disk_is_never_loaded(models: Path) -> None:
    (models / "fake-embed").mkdir()
    (models / "fake-embed" / "model.onnx").write_bytes(b"damaged")
    c, _ = start(Spy())
    assert c.get("/info").json()["state"] == "licence_required"
    assert not (models / "fake-embed" / "model.onnx").exists()


def test_a_failed_download_is_an_error_state(models: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")

    def boom(url: str, dest: Path, limit: int) -> None:
        raise OSError("secret detail")

    app = create_app({ENTRY.id: ENTRY}, fetch=boom)
    app.state.runner.prepare()
    body = TestClient(app).get("/info").json()
    assert (body["state"], body["error"]) == ("error", "download_failed")
    assert "secret" not in str(body)


def test_embed_preprocesses_like_arcface(models: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")
    c, _ = start(Spy())
    body = c.post("/embed", content=png((255, 127, 0))).json()
    assert (body["model_id"], body["dim"]) == ("fake-embed", 4)
    assert body["vector"][:3] == pytest.approx([1.0, 0.0, -1.0], abs=0.01)  # RGB, (x-127.5)/127.5


@pytest.mark.parametrize("content", [b"not an image", b"", png((0, 0, 0), 64)])
def test_embed_refuses_bad_images(
    models: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")
    c, _ = start(Spy())
    assert c.post("/embed", content=content).status_code == 422


def test_embed_caps_the_body(models: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")
    c, _ = start(Spy())
    assert c.post("/embed", content=b"x" * 1_000_001).status_code == 413


def accept(c: TestClient, **body: str) -> Any:
    runner: Runner = c.app.state.runner  # type: ignore[attr-defined]
    full = {"model": "fake-embed", "licence_sha256": LICENCE_SHA} | body
    return c.post("/accept", json=full, headers=auth(runner.dir, full["model"]))


def finish(runner: Runner) -> None:
    if runner.thread is not None:
        runner.thread.join(5)


def test_info_serves_the_upstream_licence_text_and_its_hash(models: Path) -> None:
    c, _ = start(Spy())
    body = c.get("/info").json()
    assert body["licence_text"] == ENTRY.licence_text and body["licence_sha256"] == LICENCE_SHA


def test_accepting_in_the_ui_records_it_in_the_volume_then_downloads(models: Path) -> None:
    spy = Spy()
    c, runner = start(spy)
    res = accept(c)
    finish(runner)
    assert res.status_code == 200 and spy.calls == [ENTRY.url] and runner.ready
    record = json.loads((models / "licence-accepted.json").read_text())
    assert record["model"] == "fake-embed" and record["licence_sha256"] == LICENCE_SHA
    assert record["licence_url"] == ENTRY.licence_url and record["via"] == "ui"
    assert record["accepted_at"].endswith("Z")
    assert c.get("/info").json()["state"] == "ready"


def test_a_recorded_acceptance_survives_a_restart(models: Path) -> None:
    c, runner = start(Spy())
    accept(c)
    finish(runner)
    (models / "fake-embed" / "model.onnx").unlink()  # e.g. removed: the next start downloads again
    spy = Spy()
    _, again = start(spy)
    assert spy.calls == [ENTRY.url] and again.ready


def test_a_record_for_another_licence_text_is_not_an_acceptance(models: Path) -> None:
    (models / "licence-accepted.json").write_text(json.dumps({"licence_sha256": "0" * 64}))
    spy = Spy()
    c, _ = start(spy)
    assert spy.calls == [] and c.get("/info").json()["state"] == "licence_required"


@pytest.mark.parametrize(
    ("headers", "body", "status", "code"),
    [
        ({}, {}, 401, "unauthorized"),  # anything else on the network, a web page included
        ({"Authorization": "Bearer wrong"}, {}, 401, "unauthorized"),
        ("token", {}, 401, "unauthorized"),  # the token itself never works, only a signature
        ("other", {}, 401, "unauthorized"),  # signed for another text
        (None, {"licence_sha256": "0" * 64}, 409, "licence_changed"),  # not the text shown
        (None, {"model": "other"}, 409, "licence_changed"),
    ],
)
def test_accept_refuses_without_the_token_or_for_another_text(
    models: Path, headers: Any, body: dict[str, str], status: int, code: str
) -> None:
    spy = Spy()
    c, runner = start(spy)
    full = {"model": "fake-embed", "licence_sha256": LICENCE_SHA} | body
    if headers is None:  # rightly signed for what is sent
        headers = auth(models, full["model"], full["licence_sha256"])
    elif headers == "token":
        headers = {"Authorization": f"Bearer {(models / 'runner-token').read_text()}"}
    elif headers == "other":
        headers = auth(models, sha="0" * 64)
    res = c.post("/accept", json=full, headers=headers)
    assert (res.status_code, res.json()["detail"]) == (status, code)
    assert spy.calls == [] and runner.thread is None and not runner.accepted
    assert not (models / "licence-accepted.json").exists()


def test_the_token_is_made_once_and_readable_by_the_core(models: Path) -> None:
    start(Spy())
    token = (models / "runner-token").read_text()
    assert len(token) >= 40 and (models / "runner-token").stat().st_mode & 0o777 == 0o644
    start(Spy())
    assert (models / "runner-token").read_text() == token  # a restart keeps it


def test_without_a_token_file_nothing_can_accept(
    models: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (models / "runner-token").mkdir()  # cannot be written or read
    spy = Spy()
    c, runner = start(spy)
    res = c.post("/accept", json={"model": "fake-embed", "licence_sha256": LICENCE_SHA},
                 headers={"Authorization": f"ImmaScan {sign('None', 'x')}"})  # fmt: skip
    assert res.status_code == 401 and spy.calls == [] and not runner.accepted
    assert c.get("/prove", params={"nonce": "a" * 32}).status_code == 503
    assert "cannot write the runner key" in caplog.text  # said, never the key itself


def test_prove_answers_the_core_challenge_with_the_token(models: Path) -> None:
    c, _ = start(Spy())
    token = (models / "runner-token").read_text()
    nonce = "0123456789abcdef" * 2
    assert c.get("/prove", params={"nonce": nonce}).json() == {
        "proof": sign(token, f"prove:{nonce}")
    }
    assert token not in c.get("/prove", params={"nonce": nonce}).text
    for bad in ("", "zz" * 16, "a" * 31, "a" * 65):
        assert c.get("/prove", params={"nonce": bad}).status_code == 422


def test_accept_on_an_unknown_model_is_refused(
    models: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_MODEL", "demo")
    c = TestClient(create_app())
    assert accept(c, model="demo").status_code == 404


def test_no_download_when_the_record_cannot_be_written(models: Path) -> None:
    spy = Spy()
    c, runner = start(spy)
    (models / "licence-accepted.json").mkdir()  # the write fails: fail closed
    res = accept(c)
    assert (res.status_code, res.json()["detail"]) == (500, "accept_failed")
    assert spy.calls == [] and runner.thread is None and not runner.accepted


def test_a_second_accept_while_downloading_starts_no_second_download(models: Path) -> None:
    gate = threading.Event()

    class Slow(Spy):
        def __call__(self, url: str, dest: Path, limit: int) -> None:
            gate.wait(5)
            super().__call__(url, dest, limit)

    spy = Slow()
    c, runner = start(spy)
    accept(c)
    assert c.get("/info").json()["state"] in ("starting", "downloading")
    assert accept(c).status_code == 200
    gate.set()
    finish(runner)
    assert spy.calls == [ENTRY.url] and runner.ready
    accept(c)  # already ready: nothing to do
    assert spy.calls == [ENTRY.url]


def test_the_env_var_writes_the_same_record(models: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")
    start(Spy())
    assert json.loads((models / "licence-accepted.json").read_text())["via"] == "env"


def test_the_env_var_fetches_nothing_when_the_record_fails(
    models: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_ACCEPT_LICENCE", "true")
    (models / "licence-accepted.json").mkdir()
    spy = Spy()
    c, _ = start(spy)
    assert spy.calls == [] and c.get("/info").json()["error"] == "accept_failed"


def test_accept_after_a_failed_download_tries_again(models: Path) -> None:
    c, runner = start(Spy(b"tampered"))
    accept(c)
    finish(runner)
    assert c.get("/info").json()["error"] == "checksum_mismatch"
    runner.fetch = Spy()
    accept(c)
    finish(runner)
    assert runner.ready


def test_a_prove_answer_is_never_an_accept_signature(models: Path) -> None:
    """Anyone on the network can ask /prove; its answers are signed for `prove:`, so none of
    them, whatever the nonce, can pass as the core's signature on an acceptance."""
    spy = Spy()
    c, runner = start(spy)
    for nonce in ("a" * 32, f"accept:fake-embed:{LICENCE_SHA}".encode().hex()[:64]):
        proof = c.get("/prove", params={"nonce": nonce}).json()["proof"]
        body = {"model": "fake-embed", "licence_sha256": LICENCE_SHA}
        res = c.post("/accept", json=body, headers={"Authorization": f"ImmaScan {proof}"})
        assert res.status_code == 401
    assert spy.calls == [] and not runner.accepted


def test_the_real_download_stops_at_the_size_and_leaves_no_part_file(tmp_path: Path) -> None:
    weights = tmp_path / "served.onnx"
    weights.write_bytes(WEIGHTS + b"and more")  # larger than the pinned size
    with pytest.raises(ValueError, match="too_large"):
        download(weights.as_uri(), tmp_path / "x.part", len(WEIGHTS))
    models = tmp_path / "models"
    models.mkdir()
    entry = Entry(**{**ENTRY.__dict__, "url": weights.as_uri()})
    runner = Runner(entry, models, env_accepted=True, load=lambda p: FakeSession())
    runner.prepare()  # the real fetch
    assert (runner.state, runner.error) == ("error", "download_failed")
    assert not list((models / "fake-embed").glob("*"))  # no .part, no model.onnx


SMALL = b"fake small pack"
ENTRY_S = Entry(**{**ENTRY.__dict__, "id": "fake-embed-s", "url": "https://example.invalid/s",
                   "sha256": hashlib.sha256(SMALL).hexdigest(), "size": len(SMALL)})  # fmt: skip
OTHER_LICENCE = Entry(**{**ENTRY.__dict__, "id": "other", "licence_text": "Another licence."})
PACKS = {e.id: e for e in (ENTRY, ENTRY_S, OTHER_LICENCE)}


class ByUrl(Spy):
    """Serves each pack's own bytes."""

    def __call__(self, url: str, dest: Path, limit: int) -> None:
        self.calls.append(url)
        dest.write_bytes(SMALL if url == ENTRY_S.url else WEIGHTS)


def start_packs(spy: Spy) -> tuple[TestClient, Runner]:
    app = create_app(PACKS, fetch=spy, load=lambda p: FakeSession())
    runner: Runner = app.state.runner
    runner.prepare()
    return TestClient(app), runner


def signed(models: Path, message: str) -> dict[str, str]:
    token = (models / "runner-token").read_text()
    return {"Authorization": f"ImmaScan {sign(token, message)}"}


def test_the_default_pack_follows_the_cpu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert default_model("aarch64") == default_model("arm64") == "insightface-buffalo_s"
    assert default_model("x86_64") == "insightface-buffalo_l"
    monkeypatch.setenv("IMMASCAN_MODELS_DIR", str(tmp_path))
    monkeypatch.delenv("IMMASCAN_MODEL", raising=False)
    monkeypatch.setattr("platform.machine", lambda: "aarch64")
    body = TestClient(create_app()).get("/info").json()
    assert body["id"] == "insightface-buffalo_s"
    assert body["packs"] == ["insightface-buffalo_l", "insightface-buffalo_s"]


def test_buffalo_s_is_pinned_like_buffalo_l() -> None:
    small, large = REGISTRY["insightface-buffalo_s"], REGISTRY["insightface-buffalo_l"]
    assert small.non_commercial and small.kind == "embed" and len(small.sha256) == 64
    assert "/resolve/" in small.url and "main" not in small.url.split("/resolve/")[1]
    assert (small.licence_text, small.licence_url) == (large.licence_text, large.licence_url)
    assert (small.size_px, small.dim) == (large.size_px, large.dim) and small.size < large.size


def test_progress_while_downloading(models: Path) -> None:
    gate, half = threading.Event(), threading.Event()

    class Halfway(Spy):
        def __call__(self, url: str, dest: Path, limit: int) -> None:
            assert not dest.exists()  # a stale part file was removed first
            dest.write_bytes(WEIGHTS[: len(WEIGHTS) // 2])
            half.set()
            gate.wait(5)
            dest.write_bytes(WEIGHTS)

    (models / "fake-embed").mkdir()
    (models / "fake-embed" / "model.part").write_bytes(b"stale bytes of a cut-off run")
    c, runner = start(Halfway())
    accept(c)
    half.wait(5)
    body = c.get("/info").json()
    assert body["state"] == "downloading"
    assert body["progress"] == pytest.approx((len(WEIGHTS) // 2) / len(WEIGHTS))
    gate.set()
    finish(runner)
    assert c.get("/info").json()["progress"] is None and runner.ready


def test_switching_packs_downloads_the_other_and_drops_the_first(models: Path) -> None:
    spy = ByUrl()
    c, runner = start_packs(spy)
    accept(c)
    finish(runner)
    assert c.get("/info").json()["packs"] == ["fake-embed", "fake-embed-s"]  # same licence only
    assert c.post("/select", json={"model": "fake-embed-s"}).status_code == 401
    unknown = c.post("/select", json={"model": "other"}, headers=signed(models, "select:other"))
    assert unknown.status_code == 404  # another licence is never a pack of this one
    res = c.post("/select", json={"model": "fake-embed-s"},
                 headers=signed(models, "select:fake-embed-s"))  # fmt: skip
    assert res.status_code == 200 and res.json()["id"] == "fake-embed-s"
    finish(runner)
    assert runner.ready and spy.calls == [ENTRY.url, ENTRY_S.url]  # no second acceptance
    assert not (models / "fake-embed").exists()  # one pack's weights at a time
    _, again = start_packs(Spy())  # the choice is remembered in the volume
    assert again.entry is not None and again.entry.id == "fake-embed-s"


def test_no_switch_or_removal_while_downloading(models: Path) -> None:
    gate = threading.Event()

    class Slow(ByUrl):
        def __call__(self, url: str, dest: Path, limit: int) -> None:
            gate.wait(5)
            super().__call__(url, dest, limit)

    c, runner = start_packs(Slow())
    accept(c)
    busy = c.post("/select", json={"model": "fake-embed-s"},
                  headers=signed(models, "select:fake-embed-s"))  # fmt: skip
    gone = c.post(
        "/remove", json={"model": "fake-embed"}, headers=signed(models, "remove:fake-embed")
    )
    assert (busy.status_code, gone.status_code) == (409, 409)
    gate.set()
    finish(runner)


def test_remove_deletes_the_weights_and_the_acceptance(models: Path) -> None:
    spy = Spy()
    c, runner = start(spy)
    accept(c)
    finish(runner)
    assert c.post("/remove", json={"model": "fake-embed"}).status_code == 401
    wrong = c.post("/remove", json={"model": "x"}, headers=signed(models, "remove:x"))
    assert wrong.status_code == 404
    res = c.post(
        "/remove", json={"model": "fake-embed"}, headers=signed(models, "remove:fake-embed")
    )
    assert res.status_code == 200 and res.json()["state"] == "licence_required"
    assert not (models / "fake-embed").exists() and not (models / "licence-accepted.json").exists()
    assert c.post("/embed", content=png((0, 0, 0))).status_code == 503
    accept(c)  # "Accept and download" again
    finish(runner)
    assert runner.ready and spy.calls == [ENTRY.url, ENTRY.url]


def test_info_says_whether_this_licence_text_is_accepted(models: Path) -> None:
    c, runner = start(Spy())
    assert c.get("/info").json()["accepted"] is False
    accept(c)
    finish(runner)
    assert c.get("/info").json()["accepted"] is True


def test_a_signature_for_one_change_never_works_for_another(models: Path) -> None:
    c, runner = start_packs(ByUrl())
    accept(c)
    finish(runner)
    body = {"model": "fake-embed"}
    assert (
        c.post("/remove", json=body, headers=signed(models, "select:fake-embed")).status_code == 401
    )
    assert c.post("/select", json={"model": "fake-embed-s"},
                  headers=signed(models, "remove:fake-embed-s")).status_code == 401  # fmt: skip
    assert runner.ready and (models / "licence-accepted.json").exists()


def test_embed_names_the_pack_that_made_the_vector(models: Path) -> None:
    c, runner = start(Spy())
    accept(c)
    finish(runner)
    real_infer = runner.infer

    def switched_meanwhile(png: bytes) -> tuple[str, list[float]]:
        out = real_infer(png)
        runner.entry = ENTRY_S  # a pack switch lands while this crop is being embedded
        return out

    runner.infer = switched_meanwhile  # type: ignore[method-assign]
    assert c.post("/embed", content=png((0, 0, 0))).json()["model_id"] == "fake-embed"
