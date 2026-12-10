"""One model per container (ADR 0004). `IMMASCAN_MODEL` picks a registry entry. The weights come
into the /models volume only after `IMMASCAN_ACCEPT_LICENCE=true`, are checked against their
sha256 and are never part of the image. Crops and vectors are never logged."""

import hashlib
import io
import os
import threading
import urllib.request
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from PIL import Image, UnidentifiedImageError
from starlette.exceptions import HTTPException

from immascan_model_runner.registry import REGISTRY, Entry

MAX_PNG_BYTES = 1_000_000  # a 112 px crop is a few tens of kB
CHUNK = 1 << 20


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, limit: int) -> None:
    """Stream `url` into `dest`, at most `limit` bytes."""
    req = urllib.request.Request(url, headers={"User-Agent": "immascan-model-runner"})
    with urllib.request.urlopen(req, timeout=60) as resp, dest.open("wb") as out:
        total = 0
        while chunk := resp.read(CHUNK):
            total += len(chunk)
            if total > limit:
                raise ValueError("too_large")
            out.write(chunk)


def load_session(path: Path) -> Any:
    import onnxruntime as ort

    return ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])


class Runner:
    """State of the one model: licence_required, downloading, ready or error."""

    def __init__(
        self,
        entry: Entry | None,
        models_dir: Path,
        accepted: bool,
        fetch: Callable[[str, Path, int], None] = download,
        load: Callable[[Path], Any] = load_session,
    ) -> None:
        self.entry, self.dir, self.accepted = entry, models_dir, accepted
        self.fetch, self.load = fetch, load
        self.session: Any = None
        self.state = "error" if entry is None else "starting"
        self.error: str | None = "unknown_model" if entry is None else None

    @property
    def ready(self) -> bool:
        return self.state == "ready"

    def prepare(self) -> None:
        """Verify the weights on disk, or (licence accepted) download and verify them."""
        e = self.entry
        if e is None:
            return
        path = self.dir / e.id / "model.onnx"
        try:
            if not (path.is_file() and sha256_of(path) == e.sha256):
                path.unlink(missing_ok=True)  # a damaged or foreign file is never loaded
                if not self.accepted:
                    self.state = "licence_required"
                    return
                self.state = "downloading"
                path.parent.mkdir(parents=True, exist_ok=True)
                part = path.with_suffix(".part")
                try:
                    self.fetch(e.url, part, e.size)
                    if sha256_of(part) != e.sha256:
                        self.fail("checksum_mismatch")
                        return
                    part.replace(path)
                finally:
                    part.unlink(missing_ok=True)
            self.session = self.load(path)
            self.state, self.error = "ready", None
        except Exception:  # no detail: it could carry a URL or a path
            self.fail(
                self.error or "download_failed" if self.state == "downloading" else "load_failed"
            )

    def fail(self, code: str) -> None:
        self.state, self.error = "error", code

    def infer(self, png: bytes) -> list[float]:
        e = self.entry
        assert e is not None and self.session is not None
        try:
            img = Image.open(io.BytesIO(png))
            if img.format != "PNG" or img.size != (e.size_px, e.size_px):
                raise HTTPException(422, "invalid_image")
            rgb = np.asarray(img.convert("RGB"), np.float32)
        except UnidentifiedImageError, OSError, Image.DecompressionBombError:
            raise HTTPException(422, "invalid_image") from None
        blob = ((rgb - 127.5) / 127.5).transpose(2, 0, 1)[None]  # ArcFace: RGB, (x-127.5)/127.5
        out = self.session.run(None, {self.session.get_inputs()[0].name: blob})[0]
        return [float(v) for v in np.asarray(out, np.float32).ravel()]


def create_app(
    registry: dict[str, Entry] = REGISTRY,
    fetch: Callable[[str, Path, int], None] = download,
    load: Callable[[Path], Any] = load_session,
) -> FastAPI:
    env = os.environ.get
    runner = Runner(
        registry.get(env("IMMASCAN_MODEL", "")),
        Path(env("IMMASCAN_MODELS_DIR", "/models")),
        env("IMMASCAN_ACCEPT_LICENCE", "").lower() == "true",
        fetch,
        load,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # in a thread: a 170 MB download must not keep /health from answering
        threading.Thread(target=runner.prepare, daemon=True).start()
        yield

    app = FastAPI(
        title="ImmaScan model runner",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runner = runner

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/info")
    def info() -> dict[str, Any]:
        e = runner.entry
        return {
            "id": env("IMMASCAN_MODEL") or None,
            "kind": e.kind if e else None,
            "licence": e.licence if e else None,
            "licence_url": e.licence_url if e else None,
            "non_commercial": e.non_commercial if e else None,
            "input": {"size": e.size_px, "dim": e.dim} if e else None,
            "threshold": e.threshold if e else None,
            "state": runner.state,
            "ready": runner.ready,
            "error": runner.error,
        }

    @app.post("/embed")
    async def embed(request: Request) -> dict[str, Any]:
        if runner.entry is None or runner.entry.kind != "embed":
            raise HTTPException(404, "not_found")  # a runner implements only its kind's endpoints
        if not runner.ready:
            raise HTTPException(503, "model_not_ready")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_PNG_BYTES:
                raise HTTPException(413, "too_large")
        vector = await run_in_threadpool(runner.infer, body)
        return {"model_id": runner.entry.id, "dim": len(vector), "vector": vector}

    return app


app = create_app()
