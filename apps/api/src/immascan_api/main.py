import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from immascan_api import (
    agents,
    albums,
    analyse,  # noqa: F401  registers its job
    auth,
    cleanup,
    disc_files,
    disc_photos,
    discs,
    downloads,
    drivers,
    exports,
    faces,
    geo,
    imports,
    jobs,
    models_api,
    ocr,
    ocr_debug,
    orientation,
    orientation_debug,
    people,
    photos,
    places,
    restore,
    scanners,
    scans,
    split,
    support,
    tiles,
    video_scan,
    videos,
    zygote,
)
from immascan_api.config import Settings
from immascan_api.db import make_engine, migrate
from immascan_api.models import Job


def phrase(status: int) -> str | None:
    """Standard reason phrase, None for non-standard codes."""
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return None


def problem(
    status: int, detail: str | None = None, headers: Mapping[str, str] | None = None, **extra: Any
) -> JSONResponse:
    """RFC 9457 problem document; `detail` is a code, not a sentence."""
    body: dict[str, Any] = {"type": "about:blank", "title": phrase(status) or "Error"}
    body["status"] = status
    if detail:
        body["detail"] = detail
    body |= jsonable_encoder(extra)
    return JSONResponse(body, status, headers, media_type="application/problem+json")


class WebFiles(StaticFiles):
    """The static web export; `/en/` serves `en/index.html`, unknown paths serve its 404 page."""

    async def get_response(self, path: str, scope: Any) -> Any:
        if path == "api" or path.startswith("api/"):  # unknown API route: problem+json, not HTML
            raise HTTPException(404)
        return await super().get_response(path, scope)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    zygote.boot()  # first: low-memory mode forks its job zygote while no thread runs yet
    settings = Settings.from_env()
    settings.data.mkdir(parents=True, exist_ok=True)
    # the `drivers` service mounts this (it starts after the app is healthy); made here it belongs
    # to the app's user, not to root
    (settings.data / "drivers" / "files").mkdir(parents=True, exist_ok=True)
    # nothing of this process runs yet, so its folders' .part files are crash debris; with a
    # worker container, tiles/ and geo/ belong to it (it sweeps them when it starts)
    jobs.sweep_parts(
        settings.data, "scans", *(("tiles", "geo") if settings.dispatch == "api" else ())
    )
    app.state.secret_key = auth.load_secret_key(settings.data / "secret.key")
    app.state.engine = engine = make_engine(settings.data / "immascan.db")
    migrate(engine)
    exports.provision(engine, app.state.secret_key)  # IMMASCAN_TARGET_<ID> declarations
    agents.provision(engine, settings.data)  # the server's own disc reader
    # skips running renders; the dispatcher re-queues this role's crash leftovers when it starts
    restore.queue_missing_renders(engine)
    restore.queue_retile(engine)  # masters cut before v0.8.0 (strip TIFFs), once
    disc_files.queue_missing_hashes(engine)
    if settings.dispatch == "api":  # else a worker container may be importing
        disc_photos.sweep_all(engine)
        video_scan.sweep(engine)
    video_scan.resume(engine)
    orientation.queue_first_benchmark(engine)  # which orientation model, once
    # dispatch=worker: a worker container runs the rest (`python -m immascan_api.worker`)
    only = Job.kind.in_(jobs.PINNED) if settings.dispatch == "worker" else None
    dispatcher = asyncio.create_task(jobs.run_dispatcher(engine, settings.workers, only))
    # a face runner that changed pack while the app was down is followed once it answers
    threading.Thread(target=faces.follow_compose_runner, args=(engine,), daemon=True).start()
    daily = asyncio.create_task(cleanup.daily())
    try:
        yield
    finally:
        for task in (daily, dispatcher):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="ImmaScan",
        lifespan=lifespan,
        dependencies=[Depends(auth.csrf)],
        docs_url=None,  # the schema lists every route and is public otherwise
        redoc_url=None,
        openapi_url=None,
    )
    app.state.limiter = auth.RateLimiter()
    app.state.agents = {}  # agent id -> agents.Live
    app.state.pairing = agents.Pairing()
    app.include_router(auth.router)
    app.include_router(jobs.router)
    app.include_router(exports.router)
    app.include_router(downloads.router)
    app.include_router(cleanup.router)
    app.include_router(scanners.router)
    app.include_router(scans.router)
    app.include_router(imports.router)
    app.include_router(support.router)
    app.include_router(split.router)
    app.include_router(photos.router)
    app.include_router(albums.router)
    app.include_router(restore.router)
    app.include_router(restore.settings_router)
    app.include_router(scans.settings_router)
    app.include_router(faces.router)
    app.include_router(people.router)
    app.include_router(models_api.router)
    app.include_router(orientation.router)
    app.include_router(orientation_debug.router)
    app.include_router(ocr_debug.router)
    app.include_router(ocr.settings_router)
    app.include_router(places.router)
    app.include_router(geo.router)
    app.include_router(tiles.router)
    app.include_router(drivers.router)
    app.include_router(agents.pair_router)
    app.include_router(agents.agent_router)
    app.include_router(agents.router)
    app.include_router(discs.agent_router)
    app.include_router(disc_photos.router)  # before discs: /discs/photos is no disc id
    app.include_router(discs.router)
    app.include_router(disc_files.router)
    app.include_router(video_scan.router)
    app.include_router(videos.router)

    @app.exception_handler(HTTPException)
    async def http_problem(_: Request, exc: HTTPException) -> JSONResponse:
        # Starlette fills `detail` with the status phrase when none was given; that is no code
        detail = exc.detail if exc.detail != phrase(exc.status_code) else None
        return problem(exc.status_code, detail, exc.headers, **getattr(exc, "extra", {}))

    @app.exception_handler(RequestValidationError)
    async def validation_problem(_: Request, exc: RequestValidationError) -> JSONResponse:
        # only loc + type: msg/input/ctx would carry sentences and echo submitted passwords
        return problem(422, errors=[{"loc": e["loc"], "type": e["type"]} for e in exc.errors()])

    @app.exception_handler(Exception)
    async def internal_problem(_: Request, __: Exception) -> JSONResponse:
        return problem(500, "internal_error")  # the server still logs the traceback

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": Settings.from_env().version}

    if (web_dir := Settings.from_env().web_dir).is_dir():  # absent in dev: Next serves the UI
        app.mount("/", WebFiles(directory=web_dir, html=True))
    return app


app = create_app()
