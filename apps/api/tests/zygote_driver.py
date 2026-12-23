"""Runs jobs through low-memory mode's zygote in a fresh process (test_lowmem starts it): the zygote
must fork from a single-threaded process, which a pytest worker is not.

`python zygote_driver.py DATA_DIR basic|soak|fork_fails|zygote_dies|stop` prints one JSON object:
each job's kind, status and error, plus what the handlers wrote. Exits non-zero when the jobs do not
finish in time."""

import asyncio
import errno
import json
import os
import signal
import sys
import time
from functools import cache
from pathlib import Path
from typing import Any

from immascan_api import jobs, main, zygote  # noqa: F401  main registers every handler
from immascan_api.db import make_engine, migrate
from immascan_api.models import Job
from sqlalchemy import select
from sqlalchemy.orm import Session

DATA = Path(sys.argv[1])
TIMEOUT = 120.0


def boom(payload: dict[str, Any]) -> None:
    raise ValueError("nope")


def lost(payload: dict[str, Any]) -> None:
    raise jobs.JobLost("job_lost")


def die(payload: dict[str, Any]) -> None:
    os._exit(1)  # a native lib that exits


def killed(payload: dict[str, Any]) -> None:
    os.kill(os.getpid(), signal.SIGKILL)  # the OOM killer


@cache
def model() -> bytes:
    return b"x" * (1 << 20)  # a cached session, as embeddings._session


def cached(payload: dict[str, Any]) -> None:
    before = model.cache_info().currsize
    model()
    note(payload, f"{before}")


def env(payload: dict[str, Any]) -> None:
    note(payload, os.environ.get("ZYGOTE_MARK", "-"))


def sleepy(payload: dict[str, Any]) -> None:
    time.sleep(0.05)
    note(payload, "slept")


def slow(payload: dict[str, Any]) -> None:
    note(payload, "started")
    time.sleep(1.5)
    note(payload, "finished")


def note(payload: dict[str, Any], text: str) -> None:
    with (DATA / "notes.txt").open("a") as f:
        f.write(f"{payload['n']} {payload['_job'][0]} {text}\n")


HANDLERS = {f.__name__: f for f in (boom, lost, die, killed, cached, env, sleepy, slow)}


def scenario(name: str) -> list[str]:
    if name == "basic":  # one at a time, in this order
        return ["env", "die", "noop", "cached", "cached", "killed", "boom", "lost", "env"]
    if name == "fork_fails":
        return ["noop", "noop"]
    if name == "zygote_dies":
        return []
    if name == "stop":
        return ["slow"]
    kinds = ["sleepy", "noop", "boom", "die", "cached", "env", "killed", "lost", "sleepy", "noop"]
    return [kinds[i % len(kinds)] for i in range(50)]


def add(engine: Any, kinds: list[str]) -> None:
    with Session(engine) as s, s.begin():
        for n, kind in enumerate(kinds):
            s.add(Job(kind=kind, payload={"n": n}))


def fail_first_job_fork() -> None:
    """The zygote's first fork for a job finds no memory. Its own start is the first call."""
    real, calls = os.fork, 0

    def fork() -> int:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError(errno.ENOMEM, "no memory")
        return real()

    os.fork = fork


async def stop_while_running(engine: Any) -> None:
    """What SIGTERM does: the dispatcher is cancelled, then the interpreter exits."""
    task = asyncio.create_task(jobs.run_dispatcher(engine, 1))
    while not (DATA / "notes.txt").exists():
        await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def run(engine: Any, workers: int, total: int, kill: int | None = None) -> None:
    """Until `total` jobs ended. `kill`: this process dies first, while the dispatcher idles."""
    task = asyncio.create_task(jobs.run_dispatcher(engine, workers))
    try:
        if kill:
            await asyncio.sleep(1)
            os.kill(kill, signal.SIGKILL)
            os.waitid(os.P_PID, kill, os.WEXITED | os.WNOWAIT)
            add(engine, ["noop"])
        end = time.monotonic() + TIMEOUT
        while time.monotonic() < end:
            await asyncio.sleep(0.1)
            with Session(engine) as s:
                done = s.scalars(select(Job.status).where(Job.status.in_(("done", "failed"))))
                if len(list(done)) == total:
                    return
        raise SystemExit("jobs did not finish in time")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def drive(name: str) -> None:
    jobs.HANDLERS.update(HANDLERS)
    if name == "fork_fails":
        fail_first_job_fork()
    zygote.boot()  # the real start: refuses when a thread runs
    z = zygote.running()
    assert z is not None, "zygote did not start"
    os.environ["ZYGOTE_MARK"] = "set-after-start"  # must still reach the children
    DATA.mkdir(parents=True, exist_ok=True)
    engine = make_engine(DATA / "immascan.db")
    migrate(engine)
    kinds = scenario(name)
    add(engine, kinds)
    if name == "stop":
        return asyncio.run(stop_while_running(engine))
    if name == "zygote_dies":
        asyncio.run(run(engine, 1, 1, kill=z.pid))
    else:
        asyncio.run(run(engine, 2 if name == "soak" else 1, len(kinds)))
    with Session(engine) as s:
        rows = [
            {"n": j.payload["n"], "kind": j.kind, "status": j.status, "error": j.error}
            for j in s.scalars(select(Job).order_by(Job.id))
        ]
    engine.dispose()
    notes = (DATA / "notes.txt").read_text().splitlines() if (DATA / "notes.txt").exists() else []
    print(
        json.dumps({"jobs": rows, "notes": notes, "zygote": z.pid, "alive": zygote.running() is z})
    )
    if name != "zygote_dies":
        z.stop()


if __name__ == "__main__":
    drive(sys.argv[2])
