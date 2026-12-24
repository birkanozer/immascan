"""The job dispatcher on its own: `python -m immascan_api.worker` (the `worker` compose profile).

Runs every job kind except the pinned ones (scans need the scanner, which only the API container
sees) from the same `/data` as the API, which then runs with `IMMASCAN_DISPATCH=worker`. The API
migrates the DB; this refuses to start on one that is not at head, and once the DB moves past
its head (a newer API migrated it) it finishes its running jobs and exits non-zero, so compose
restarts it.
"""

import asyncio
import contextlib
import logging
import os
import signal
import sys

from immascan_api import (
    jobs,
    main,  # noqa: F401  imports every handler module
    orientation,
    video_scan,
    zygote,
)
from immascan_api.config import Settings
from immascan_api.db import at_head, make_engine
from immascan_api.models import Job

log = logging.getLogger("immascan_api.worker")


async def serve() -> None:
    zygote.boot()  # first: low-memory mode forks its job zygote while no thread runs yet
    settings = Settings.from_env()
    engine = make_engine(settings.data / "immascan.db")
    try:
        if not at_head(engine):
            log.error("database not migrated yet: start the API first")
            sys.exit(1)
        # as PID 1 in a container, SIGTERM does nothing unless handled
        task = asyncio.current_task()
        assert task is not None
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        jobs.sweep_parts(settings.data, "tiles", "geo")  # its own jobs' crash debris
        video_scan.sweep(engine)
        orientation.note_env(
            engine
        )  # it cuts, so its IMMASCAN_ORIENTATION is the one Settings shows
        log.info("worker started")
        try:
            await jobs.run_dispatcher(
                engine,
                settings.workers,
                Job.kind.not_in(jobs.PINNED),
                heartbeat=settings.data / jobs.HEARTBEAT,
                role="worker",
                stop=lambda: not at_head(engine),
            )
        except asyncio.CancelledError:
            return  # SIGTERM
        log.error("database migrated past this worker's code: exiting for a restart")
        sys.exit(1)
    finally:
        engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("IMMASCAN_LOG_LEVEL", "info").upper(),
        format="%(levelname)s %(name)s: %(message)s",
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve())
