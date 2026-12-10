import hashlib
import io
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_model_runner.main import Runner, create_app, sha256_of
from immascan_model_runner.registry import REGISTRY, Entry
from PIL import Image

WEIGHTS = b"fake weights, not an onnx file"
ENTRY = Entry(
    id="fake-embed", kind="embed", url="https://example.invalid/m.onnx",  # leak-scan: allow
    sha256=hashlib.sha256(WEIGHTS).hexdigest(), size=len(WEIGHTS), licence="NC-test",
    licence_url="https://example.invalid/licence", non_commercial=True, size_px=112, dim=4,
    threshold=0.3,
)  # fmt: skip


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
