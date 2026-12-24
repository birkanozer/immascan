"""Runs jobs through low-memory mode's zygote in a fresh process (test_lowmem starts it): the zygote
must fork from a single-threaded process, which a pytest worker is not.

`python zygote_driver.py DATA_DIR basic|again|soak|fork_fails|zygote_dies|stop|render` prints
one JSON object: each job's kind, status and error, plus what the handlers wrote. Exits non-zero
when the jobs do not finish in time."""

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

import pyvips
from immascan_api import decode, jobs, main, photos, restore, zygote  # noqa: F401  main: handlers
from immascan_api.db import make_engine, migrate
from immascan_api.models import Job, Photo, PhotoOriginal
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


def again(payload: dict[str, Any]) -> None:
    """Gives the worker back once, then finishes."""
    first = not (DATA / "notes.txt").exists()
    note(payload, "slice")
    if first:
        raise jobs.Again


def slow(payload: dict[str, Any]) -> None:
    note(payload, "started")
    time.sleep(1.5)
    note(payload, "finished")


def note(payload: dict[str, Any], text: str) -> None:
    with (DATA / "notes.txt").open("a") as f:
        f.write(f"{payload['n']} {payload['_job'][0]} {text}\n")


HANDLERS = {f.__name__: f for f in (boom, lost, die, killed, cached, env, sleepy, slow, again)}


def scenario(name: str) -> list[str]:
    if name == "basic":  # one at a time, in this order
        return ["env", "die", "noop", "cached", "cached", "killed", "boom", "lost", "env"]
    if name == "fork_fails":
        return ["noop", "noop"]
    if name == "zygote_dies":
        return []
    if name == "stop":
        return ["slow"]
    if name == "again":
        return ["again"]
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


process = restore.process


def too_much(data: Path, photo: Photo) -> pyvips.Image:
    """`restore.process`; with dust, the OOM killer comes."""
    note({"n": "-", "_job": "-"}, "render")
    if photo.dust and photo.dust["enabled"]:
        os.kill(os.getpid(), signal.SIGKILL)
    return process(data, photo)


def killed_render(engine: Any) -> dict[str, Any]:
    """A disc photo gets a render, then settings whose render is killed: what is left of it at
    each step."""
    folder = DATA / "photos" / "disc"
    folder.mkdir(parents=True)
    master = folder / "original-0123456789ab.jpg"
    grey = pyvips.Image.gaussnoise(300, 200, mean=128, sigma=20).cast("uchar")
    grey.bandjoin([grey, grey]).copy(interpretation="srgb").jpegsave(str(master))
    size = decode.make_preview(master, folder / "preview.jpg")
    pyvips.Image.black(300, 200).pngsave(str(folder / "dustmask.png"))
    on = restore.ColourOut(enabled=True).model_dump()
    dust = restore.DustOut(enabled=True, approved=True, mask=True).model_dump()
    steps: dict[str, Any] = {}

    def look(step: str, s: Session) -> None:
        s.expire_all()
        photo = s.scalars(select(Photo)).one()
        steps[step] = {
            "jobs": [[j.status, j.error] for j in s.scalars(select(Job).order_by(Job.id))],
            "render": bool(photo.render_path),
            "shown": photos.get_image(photo.id, s).status_code,
        }

    with Session(engine, expire_on_commit=False) as s:
        file = PhotoOriginal(
            path="A.JPG", sha256="0", size=1, width=size[0], height=size[1], format="jpeg",
            analysed=2,
        )  # fmt: skip
        photo = Photo(
            id="disc", index=0, rect={}, status="ready", original=file, colour=on,
            master_path=str(master.relative_to(DATA)),
        )  # fmt: skip
        s.add(photo)
        s.flush()
        restore.enqueue_render(s, photo)
        s.commit()
        asyncio.run(run(engine, 1, 1))
        look("rendered", s)
        photo.dust = dust
        restore.enqueue_render(s, photo)
        s.commit()
        asyncio.run(run(engine, 1, 2))
        restore.queue_missing_renders(engine)  # the next start
        look("killed", s)
        job = s.scalars(select(Job).where(Job.status == "failed")).one()
        jobs.retry_job(job.id, s)
        asyncio.run(run(engine, 1, 2))
        look("again", s)
        photo.dust = None
        restore.enqueue_render(s, photo)  # dust off: the render from before, from its file
        s.commit()
        look("dust off", s)
        asyncio.run(run(engine, 1, 3))
        look("end", s)
    return steps


def drive(name: str) -> None:
    jobs.HANDLERS.update(HANDLERS)
    restore.process = too_much
    if name == "fork_fails":
        fail_first_job_fork()
    zygote.boot()  # the real start: refuses when a thread runs
    z = zygote.running()
    assert z is not None, "zygote did not start"
    os.environ["ZYGOTE_MARK"] = "set-after-start"  # must still reach the children
    DATA.mkdir(parents=True, exist_ok=True)
    engine = make_engine(DATA / "immascan.db")
    migrate(engine)
    if name == "render":
        steps = killed_render(engine)
        notes = (DATA / "notes.txt").read_text().splitlines()
        print(json.dumps({"steps": steps, "renders": len(notes), "alive": zygote.running() is z}))
        return z.stop()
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
