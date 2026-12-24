import hashlib
import lzma
import os
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import immascan_api.db
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import embeddings, imaging, ocr, orientation
from immascan_api.main import create_app
from sqlalchemy import URL, create_engine

# Exports run exiftool. Without a system one, use the copy scripts/dev_exiftool.sh extracts.
_EXIFTOOL = Path.home() / ".cache" / "immascan" / "exiftool"
if shutil.which("exiftool") is None and (_EXIFTOOL / "exiftool").exists():
    os.environ["PATH"] = f"{_EXIFTOOL}{os.pathsep}{os.environ['PATH']}"
    os.environ["PERL5LIB"] = str(_EXIFTOOL)

REPO = Path(__file__).parents[3]


def _ffmpeg_pin() -> str:
    """As in scripts/dev_ffmpeg.sh: a cached build goes with the version and the options it has."""
    with (REPO / "docker" / "Dockerfile").open("rb") as f:
        pin = [ln for ln in f if re.match(rb"ENV FFMPEG_URL|ADD .*FFMPEG_URL", ln)]
    script = (REPO / "docker" / "build-ffmpeg.sh").read_bytes()
    return hashlib.sha256(b"".join(pin) + script).hexdigest()[:12]


# Videos need our own ffmpeg, built by scripts/dev_ffmpeg.sh. Not the system's: it can do more than
# ours, so a test would pass on what the image cannot do.
os.environ.setdefault(
    "IMMASCAN_FFMPEG_DIR", str(Path.home() / ".cache" / "immascan" / "ffmpeg" / _ffmpeg_pin())
)
CLIPS = Path(__file__).parent / "clips"


@pytest.fixture(autouse=True)
def data_dir(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Every test gets its own data dir; no engine may point outside pytest's tmp area."""
    root = tmp_path_factory.getbasetemp().resolve()

    def guarded(url: URL, **kw: Any) -> Any:
        if not Path(url.database or "").resolve().is_relative_to(root):
            raise RuntimeError(f"tests must not touch a DB outside {root}: {url.database}")
        return create_engine(url, **kw)

    monkeypatch.setattr(immascan_api.db, "create_engine", guarded)
    monkeypatch.setenv("IMMASCAN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("IMMASCAN_MODEL_RUNNER", "")  # no default runner probe; a test opts in
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "0")  # a small CI host must not flip defaults
    return tmp_path / "data"


@pytest.fixture(autouse=True)
def no_learned_models(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Results on synthetic prints must not depend on whether this host has the orientation, the
    embedding or the OCR model (synthetic prints look alike to DINOv2: cosine up to ~0.94; OCR
    would add a job to every cut): tests see the other weights only (a test that wants one
    points the dir back)."""
    hidden = {imaging.ORIENT_MODEL, imaging.ORIENT_HEAD, embeddings.MODEL_FILE, ocr.DET, ocr.REC}
    real = next(filter(None, map(imaging.weights_file, hidden)), None)
    if real is None:
        return
    weights = tmp_path_factory.mktemp("weights")
    for f in real.parent.iterdir():
        if f.name not in hidden:
            (weights / f.name).symlink_to(f)
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(weights))


@pytest.fixture(autouse=True)
def no_start_benchmark(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that shows the weights again would get the start-up orientation benchmark (v1 + v2,
    ~20 s of CPU) holding a worker, and its waits time out under xdist. test_orientation calls
    the real one directly."""
    monkeypatch.setattr(orientation, "queue_first_benchmark", lambda engine: None)


@pytest.fixture
def clip(tmp_path: Path) -> Callable[[str], Path]:
    """The path of a video clip (clips/SOURCES.md) in this test's folder. `title.vob` is one DVD
    title of three recordings, 10 s. Without our ffmpeg the test fails: a skip would hide it in the
    gate. IMMASCAN_SKIP_VIDEO_TESTS=1 skips it on a machine that cannot have one."""
    if not (Path(os.environ["IMMASCAN_FFMPEG_DIR"]) / "ffmpeg").exists():
        if os.environ.get("IMMASCAN_SKIP_VIDEO_TESTS") == "1":
            pytest.skip("IMMASCAN_SKIP_VIDEO_TESTS")
        pytest.fail("our own ffmpeg is not here: run scripts/dev_ffmpeg.sh")

    def get(name: str) -> Path:
        path = tmp_path / name
        if name == "title.vob":
            path.write_bytes(b"".join((CLIPS / f"title_{n}.vob").read_bytes() for n in (1, 2, 3)))
        elif (packed := CLIPS / f"{name}.xz").exists():
            path.write_bytes(lzma.decompress(packed.read_bytes()))
        else:
            shutil.copy(CLIPS / name, path)
        return path

    return get


def write_jpeg(path: Path) -> None:
    """A real (tiny) JPEG: exports run exiftool over it, which refuses stand-in bytes."""
    pyvips.Image.black(8, 8).write_to_file(str(path))


CSRF = {"X-ImmaScan": "1"}
PASSWORD = "correct horse"


@pytest.fixture
def anon_client() -> Iterator[TestClient]:
    """No CSRF header, no session. Entering runs the lifespan: migrations + dispatcher."""
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def app_client(anon_client: TestClient) -> TestClient:
    """Password set, logged in, CSRF header on every request."""
    anon_client.headers.update(CSRF)
    assert anon_client.post("/api/setup", json={"password": PASSWORD}).status_code == 204
    assert anon_client.post("/api/login", json={"password": PASSWORD}).status_code == 204
    return anon_client


@pytest.fixture
def ripper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for `immascan-ripper index` that finds no files. Ask for it before the app: the
    job workers keep the environment of its start (`usefixtures`)."""
    script = tmp_path / "ripper"
    script.write_text("""#!/bin/sh\necho '{"end": true, "filesystem": null, "warnings": []}'\n""")
    script.chmod(0o755)
    monkeypatch.setenv("IMMASCAN_RIPPER_BIN", str(script))
    return script


def reader(client: TestClient, key: str = "", ip: str = "127.0.0.1") -> TestClient:
    """A disc reader's side of a running app: no session, its own address, `key` as its Bearer."""
    headers = CSRF | ({"Authorization": f"Bearer {key}"} if key else {})
    return TestClient(client.app, client=(ip, 50000), headers=headers)


@pytest.fixture
def agent(app_client: TestClient) -> TestClient:
    """A paired disc reader named "desktop"."""
    code = app_client.post("/api/agents/code").json()["code"]
    body = {"code": code, "host": "desktop", "version": "1.0", "protocol": 1}
    r = reader(app_client).post("/api/agent/pair", json=body)
    assert r.status_code == 200, r.text
    return reader(app_client, r.json()["key"])
