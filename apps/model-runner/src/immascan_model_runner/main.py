"""One model per container (ADR 0004). `IMMASCAN_MODEL` picks a registry entry. The weights come
into the /models volume only after the licence is accepted (`POST /accept` from the core, or
`IMMASCAN_ACCEPT_LICENCE=true`), which is first recorded in that volume; they are checked against
their sha256 and are never part of the image. Crops and vectors are never logged."""

import hashlib
import hmac
import io
import json
import logging
import os
import platform
import secrets
import shutil
import threading
import urllib.request
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import numpy as np
from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, StringConstraints
from starlette.exceptions import HTTPException

from immascan_model_runner.registry import REGISTRY, Entry, default_model

MAX_PNG_BYTES = 1_000_000  # a 112 px crop is a few tens of kB
CHUNK = 1 << 20
RECORD = "licence-accepted.json"  # in /models, next to the weights it allowed
TOKEN_FILE = "runner-token"  # in /models; the core mounts the volume read-only to read it
SELECTED = "selected-model"  # in /models: the pack chosen in Settings > Models


class Busy(Exception):
    """A download or start-up is running: no other change until it ends."""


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


def ensure_token(models_dir: Path) -> str | None:
    """The secret `POST /accept` needs: made once into the volume, which only the core also
    mounts (read-only, under another uid in dev, so world-readable). None if it cannot be
    written: then only IMMASCAN_ACCEPT_LICENCE can accept."""
    path = models_dir / TOKEN_FILE
    try:
        if token := path.read_text().strip():
            return token
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    tmp = models_dir / f"{TOKEN_FILE}.tmp"
    try:
        tmp.write_text(token)
        tmp.chmod(0o644)
        tmp.replace(path)
    except OSError as e:  # the key itself is never logged
        logging.getLogger(__name__).warning(
            "cannot write the runner key into %s (%s): only IMMASCAN_ACCEPT_LICENCE can accept",
            models_dir, type(e).__name__,
        )  # fmt: skip
        return None
    return token


def sign(token: str, message: str) -> str:
    """HMAC-SHA256 with the shared token: what the core and the runner show each other instead
    of the token itself, which never crosses the network. Messages start with their purpose
    (`prove:`, `accept:`), so a proof for one is never valid for the other."""
    return hmac.new(token.encode(), message.encode(), hashlib.sha256).hexdigest()


def licence_sha256(e: Entry) -> str:
    return hashlib.sha256(e.licence_text.encode()).hexdigest()


class Runner:
    """State of the one model: starting, licence_required, downloading, ready or error. Its
    `packs` are the registry entries under the same licence it can switch to (one at a time)."""

    def __init__(
        self,
        entry: Entry | None,
        models_dir: Path,
        env_accepted: bool,
        fetch: Callable[[str, Path, int], None] = download,
        load: Callable[[Path], Any] = load_session,
        registry: dict[str, Entry] | None = None,
    ) -> None:
        self.entry, self.dir, self.env_accepted = entry, models_dir, env_accepted
        self.fetch, self.load = fetch, load
        self.registry = registry or ({entry.id: entry} if entry else {})
        self.session: Any = None
        self.state = "error" if entry is None else "starting"
        self.error: str | None = "unknown_model" if entry is None else None
        self.lock = threading.Lock()  # state changes vs. /accept: one download at a time
        self.thread: threading.Thread | None = None
        self.accepted = self.recorded()

    @property
    def ready(self) -> bool:
        return self.state == "ready"

    @property
    def packs(self) -> list[str]:
        e = self.entry
        return [] if e is None else sorted(
            i for i, o in self.registry.items()
            if o.kind == e.kind and licence_sha256(o) == licence_sha256(e)
        )  # fmt: skip

    def start(self) -> None:
        """Run `prepare` in a thread: a download must not keep the API from answering."""
        self.thread = threading.Thread(target=self.prepare, daemon=True)
        self.thread.start()

    def busy(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def progress(self) -> float | None:
        """While downloading: the share of the pinned size already on disk."""
        e = self.entry
        if e is None or self.state != "downloading":
            return None
        try:
            done = (self.dir / e.id / "model.part").stat().st_size
        except OSError:
            done = 0
        return min(1.0, done / e.size)

    def recorded(self) -> bool:
        """An acceptance of exactly this licence text is on record in the volume."""
        if self.entry is None:
            return False
        try:
            record = json.loads((self.dir / RECORD).read_text())
        except OSError, ValueError:
            return False
        return isinstance(record, dict) and record.get("licence_sha256") == licence_sha256(
            self.entry
        )

    def record(self, via: str) -> None:
        """Write the acceptance to the volume (atomically); raises OSError when it cannot."""
        e = self.entry
        assert e is not None
        body = {
            "model": e.id, "licence_url": e.licence_url, "licence_sha256": licence_sha256(e),
            "accepted_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "via": via,
        }  # fmt: skip
        tmp = self.dir / f"{RECORD}.tmp"
        tmp.write_text(json.dumps(body))
        tmp.replace(self.dir / RECORD)

    def accept(self) -> None:
        """The user accepted the licence (`POST /accept`): record it, then download unless a
        download already runs or the model is ready. Nothing is fetched if the record fails."""
        with self.lock:
            if not self.accepted:
                self.record("ui")
                self.accepted = True
            if self.state not in ("licence_required", "error"):
                return  # starting (its prepare sees the acceptance), downloading or ready
            self.state, self.error = "starting", None
            self.start()

    def select(self, entry: Entry) -> None:
        """Serve another pack (Settings > Models), remembered in the volume; it downloads when
        the licence is accepted (packs share it). The previous pack's weights go once the new
        one is ready."""
        with self.lock:
            if self.busy():
                raise Busy
            tmp = self.dir / f"{SELECTED}.tmp"
            tmp.write_text(entry.id)
            tmp.replace(self.dir / SELECTED)
            self.entry, self.session = entry, None
            self.state, self.error = "starting", None
            self.accepted = self.recorded()
            self.start()

    def remove(self) -> None:
        """Delete every pack's weights and the acceptance record: the licence must be accepted
        again before anything is downloaded (IMMASCAN_ACCEPT_LICENCE applies at the next start)."""
        with self.lock:
            if self.busy():
                raise Busy
            self.session = None
            for pack in self.packs:
                shutil.rmtree(self.dir / pack, ignore_errors=True)
            (self.dir / RECORD).unlink(missing_ok=True)
            self.accepted = self.env_accepted = False
            self.state, self.error = "licence_required", None

    def prepare(self) -> None:
        """Verify the weights on disk, or (licence accepted) download and verify them."""
        e = self.entry
        if e is None:
            return
        path = self.dir / e.id / "model.onnx"
        try:
            if not (path.is_file() and sha256_of(path) == e.sha256):
                path.unlink(missing_ok=True)  # a damaged or foreign file is never loaded
                with self.lock:
                    if not self.accepted and self.env_accepted:
                        try:
                            self.record("env")
                        except OSError:
                            self.fail("accept_failed")  # fail closed: nothing is fetched
                            return
                        self.accepted = True
                    if not self.accepted:
                        self.state = "licence_required"
                        return
                    self.state = "downloading"
                path.parent.mkdir(parents=True, exist_ok=True)
                part = path.with_suffix(".part")
                part.unlink(missing_ok=True)  # a stale one from a cut-off run is never resumed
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
            for pack in self.packs:  # one pack's weights in the volume at a time
                if pack != e.id:
                    shutil.rmtree(self.dir / pack, ignore_errors=True)
        except Exception:  # no detail: it could carry a URL or a path
            self.fail(
                self.error or "download_failed" if self.state == "downloading" else "load_failed"
            )

    def fail(self, code: str) -> None:
        self.state, self.error = "error", code

    def infer(self, png: bytes) -> tuple[str, list[float]]:
        """The vector and the id of the pack that made it."""
        e, session = self.entry, self.session  # a pack switch may swap them meanwhile
        assert e is not None and session is not None
        try:
            img = Image.open(io.BytesIO(png))
            if img.format != "PNG" or img.size != (e.size_px, e.size_px):
                raise HTTPException(422, "invalid_image")
            rgb = np.asarray(img.convert("RGB"), np.float32)
        except UnidentifiedImageError, OSError, Image.DecompressionBombError:
            raise HTTPException(422, "invalid_image") from None
        blob = ((rgb - 127.5) / 127.5).transpose(2, 0, 1)[None]  # ArcFace: RGB, (x-127.5)/127.5
        out = session.run(None, {session.get_inputs()[0].name: blob})[0]
        return e.id, [float(v) for v in np.asarray(out, np.float32).ravel()]


class ModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Annotated[str, StringConstraints(max_length=64)]


class AcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Annotated[str, StringConstraints(max_length=64)]
    licence_sha256: Annotated[str, StringConstraints(max_length=64)]


def create_app(
    registry: dict[str, Entry] = REGISTRY,
    fetch: Callable[[str, Path, int], None] = download,
    load: Callable[[Path], Any] = load_session,
) -> FastAPI:
    env = os.environ.get
    models = Path(env("IMMASCAN_MODELS_DIR", "/models"))
    try:  # the pack chosen in Settings, then IMMASCAN_MODEL, then the one for this CPU
        chosen = (models / SELECTED).read_text().strip()
    except OSError:
        chosen = ""
    wanted = (
        chosen if chosen in registry else env("IMMASCAN_MODEL") or default_model(platform.machine())
    )
    runner = Runner(
        registry.get(wanted),
        models,
        env("IMMASCAN_ACCEPT_LICENCE", "").lower() == "true",
        fetch,
        load,
        registry,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        runner.start()
        yield

    app = FastAPI(
        title="ImmaScan model runner",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runner = runner
    token = ensure_token(runner.dir)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/info")
    def info() -> dict[str, Any]:
        e = runner.entry
        return {
            "id": e.id if e else wanted,
            "kind": e.kind if e else None,
            "licence": e.licence if e else None,
            "licence_url": e.licence_url if e else None,
            "licence_text": e.licence_text if e else None,
            "licence_sha256": licence_sha256(e) if e else None,
            "non_commercial": e.non_commercial if e else None,
            "input": {"size": e.size_px, "dim": e.dim} if e else None,
            "threshold": e.threshold if e else None,
            "state": runner.state,
            "ready": runner.ready,
            "accepted": runner.accepted if e else None,  # this licence text is on record
            "error": runner.error,
            "progress": runner.progress(),
            "packs": runner.packs,  # what Settings may switch this runner to
        }

    def authorize(request: Request, message: str) -> None:
        """Only the core holds the token: it signs exactly this change."""
        given = request.headers.get("Authorization", "").encode()
        if token is None or not hmac.compare_digest(
            given, f"ImmaScan {sign(token, message)}".encode()
        ):
            raise HTTPException(401, "unauthorized")

    @app.get("/prove")
    def prove(nonce: Annotated[str, Query(pattern=r"^[0-9a-f]{32,64}$")]) -> dict[str, str]:
        """The core's challenge before it registers this runner by its compose name: only the
        holder of the token in this volume can answer it."""
        if token is None:
            raise HTTPException(503, "no_token")
        return {"proof": sign(token, f"prove:{nonce}")}

    @app.post("/accept")
    def accept(body: AcceptIn, request: Request) -> dict[str, Any]:
        """Called by the core after the signed-in user pressed "Accept and download" under the
        text from `/info`. Only the core holds the token (no host port is published either); it
        signs exactly this model and text, so a replay can only accept the same text again."""
        authorize(request, f"accept:{body.model}:{body.licence_sha256}")
        e = runner.entry
        if e is None:
            raise HTTPException(404, "unknown_model")
        if body.model != e.id or body.licence_sha256 != licence_sha256(e):
            raise HTTPException(409, "licence_changed")  # not the text the user was shown
        try:
            runner.accept()
        except OSError:
            raise HTTPException(500, "accept_failed") from None
        return info()

    @app.post("/select")
    def select(body: ModelIn, request: Request) -> dict[str, Any]:
        """Settings > Models switched the pack (signed by the core)."""
        authorize(request, f"select:{body.model}")
        if body.model not in runner.packs:
            raise HTTPException(404, "unknown_model")
        if runner.entry is not None and body.model != runner.entry.id:
            try:
                runner.select(registry[body.model])
            except Busy:
                raise HTTPException(409, "runner_busy") from None
            except OSError:
                raise HTTPException(500, "select_failed") from None
        return info()

    @app.post("/remove")
    def remove(body: ModelIn, request: Request) -> dict[str, Any]:
        """Settings > Models removed the weights (signed by the core): they and the acceptance
        record go; "Accept and download" brings them back."""
        authorize(request, f"remove:{body.model}")
        if runner.entry is None or body.model != runner.entry.id:
            raise HTTPException(404, "unknown_model")
        try:
            runner.remove()
        except Busy:
            raise HTTPException(409, "runner_busy") from None
        return info()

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
        model_id, vector = await run_in_threadpool(runner.infer, body)
        return {"model_id": model_id, "dim": len(vector), "vector": vector}

    return app


app = create_app()
