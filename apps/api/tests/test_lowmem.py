"""Low-memory mode (m34): detection, defaults that explicit settings override, lean sessions
released after a job, and jobs run by the zygote (in a fresh process: zygote_driver.py)."""

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import tracemalloc
from collections import Counter
from collections.abc import Callable
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import numpy as np
import pytest
import pyvips
from conftest import CSRF, PASSWORD
from fastapi.testclient import TestClient
from immascan_api import (
    auth,
    embeddings,
    exiftool,
    exports,
    faces,
    imaging,
    jobs,
    lowmem,
    ocr,
    restore,
    scans,
    zygote,
)
from immascan_api.db import make_engine, migrate, new_id
from immascan_api.models import Export, Job, Photo, Scan
from immascan_api.orientation import KIND, queue_first_benchmark  # the real one (conftest stubs it)
from sqlalchemy import select
from sqlalchemy.orm import Session
from synthetic import Print, page
from test_faces import FACE, add_photo, needs_sface

MiB = 1 << 20
DRIVER = Path(__file__).with_name("zygote_driver.py")
MODELS = Path.home() / ".cache/immascan/models"


@pytest.fixture
def low(monkeypatch: pytest.MonkeyPatch) -> None:
    """Low-memory mode on; request it before app_client."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")


def test_memory_is_the_smaller_of_cgroup_limit_and_memtotal(tmp_path: Path) -> None:
    cg, v1, info = tmp_path / "memory.max", tmp_path / "limit_in_bytes", tmp_path / "meminfo"
    info.write_text("MemTotal:         427924 kB\nMemFree:           1000 kB\n")
    cg.write_text("max\n")  # no limit: the host's memory
    assert lowmem.read_memory([cg, v1], info) == 427924 * 1024
    cg.write_text("335544320\n")  # --memory=320m on a big host
    info.write_text("MemTotal:       32000000 kB\n")
    assert lowmem.read_memory([cg, v1], info) == 320 * MiB
    cg.unlink()  # cgroup v1
    v1.write_text("335544320\n")
    assert lowmem.read_memory([cg, v1], info) == 320 * MiB
    v1.write_text("9223372036854771712\n")  # its "no limit"
    assert lowmem.read_memory([cg, v1], info) == 32000000 * 1024
    v1.unlink()  # no memory controller: MemTotal alone
    assert lowmem.read_memory([cg, v1], info) == 32000000 * 1024
    info.unlink()
    assert lowmem.read_memory([cg, v1], info) is None


@pytest.mark.parametrize(
    ("env", "memory", "on", "by"),
    [
        (None, 320 * MiB, True, "memory"),
        (None, 900 * MiB, True, "memory"),  # a board sold as 1 GB
        (None, 1024 * MiB, True, "memory"),  # mem_limit: 1g
        (None, 1024 * MiB + 1, False, "memory"),
        (None, 1900 * MiB, False, "memory"),  # a 2 GB board
        (None, None, False, "memory"),
        ("0", 320 * MiB, False, "env"),
        ("1", 8192 * MiB, True, "env"),
    ],
)
def test_detection_and_override(
    monkeypatch: pytest.MonkeyPatch, env: str | None, memory: int | None, on: bool, by: str
) -> None:
    monkeypatch.setattr(lowmem, "memory", lambda: memory)
    if env is None:
        monkeypatch.delenv("IMMASCAN_LOW_MEMORY")
    else:
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", env)
    assert (lowmem.active(), lowmem.state().by) == (on, by)


def test_override_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "yes")
    with pytest.raises(ValueError, match="IMMASCAN_LOW_MEMORY"):
        lowmem.active()


def test_entrypoint_exports_only_unset_variables_in_low_memory_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert lowmem.exports({}) == ""  # conftest: off
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    lines = lowmem.exports({"VIPS_CONCURRENCY": "4"}).splitlines()
    assert "export MALLOC_ARENA_MAX=2" in lines and "export OPENBLAS_NUM_THREADS=1" in lines
    assert not any("VIPS_CONCURRENCY" in line for line in lines)  # set by the user: kept
    out = subprocess.run(
        [sys.executable, "-m", "immascan_api.lowmem"], capture_output=True, text=True, check=True
    ).stdout
    assert "export MALLOC_TRIM_THRESHOLD_=131072" in out


def test_entrypoint_keeps_temporary_files_on_the_data_volume(
    low: None, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left, busy = data_dir / "tmp" / "immascan-export-old", data_dir / "tmp" / "immascan-export-new"
    left.mkdir(parents=True)
    busy.mkdir()
    (named := data_dir / "tmp" / "vips-0-1.v").touch()  # libvips' own, on NFS or SMB
    for old in (left, named):
        os.utime(old, (1, 1))
    assert f"export TMPDIR={data_dir}/tmp" in lowmem.exports({}).splitlines()
    assert not left.exists() and not named.exists()
    assert busy.exists()  # another container's
    assert "TMPDIR" not in lowmem.exports({"TMPDIR": "/scratch"})
    (tmp := data_dir / "file").touch()
    monkeypatch.setenv("IMMASCAN_DATA", str(tmp))  # cannot be made: the app still starts
    assert "TMPDIR" not in lowmem.exports({}) and "MALLOC_ARENA_MAX" in lowmem.exports({})


def test_ort_sessions_are_lean_only_in_low_memory_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    opts = lowmem.ort_options(2)
    assert (opts.intra_op_num_threads, opts.enable_cpu_mem_arena) == (2, True)
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    opts = lowmem.ort_options(2)
    assert opts.intra_op_num_threads == 1
    assert not opts.enable_cpu_mem_arena and not opts.enable_mem_pattern
    package = Path(lowmem.__file__).parent
    own = [f.name for f in package.glob("*.py") if "ort.SessionOptions(" in f.read_text()]
    assert own == ["lowmem.py"]  # every session takes its options from here


@pytest.mark.skipif(
    not (MODELS / imaging.ORIENT_MODEL).exists(), reason="needs scripts/dev_models.sh"
)
def test_a_job_releases_its_sessions_in_low_memory_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    path = MODELS / imaging.ORIENT_MODEL
    imaging._orient_session.cache_clear()

    def job(payload: dict[str, object]) -> None:
        session = imaging._orient_session(path)
        assert session.get_session_options().intra_op_num_threads == 1  # lean
        assert imaging._orient_session.cache_info().currsize == 1

    jobs._lean(job, {})
    assert imaging._orient_session.cache_info().currsize == 0  # dropped with the job


def test_low_memory_turns_ocr_off_by_default_and_the_switch_wins(
    low: None, app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "available", lambda: True)
    assert app_client.get("/api/settings/ocr").json() == {"enabled": False}
    engine = app_client.app.state.engine  # type: ignore[attr-defined]

    def queued_reads() -> int:
        with Session(engine) as s, s.begin():
            photo = SimpleNamespace(id=new_id())  # enqueue only sets fields and reads the id
            ocr.enqueue(s, photo)  # type: ignore[arg-type]
            return len(s.scalars(select(Job).where(Job.kind == "photo_ocr")).all())

    assert queued_reads() == 0
    r = app_client.put("/api/settings/ocr", json={"enabled": True})
    assert r.json() == {"enabled": True}
    assert queued_reads() == 1
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "0")
    app_client.put("/api/settings/ocr", json={"enabled": False})
    assert app_client.get("/api/settings/ocr").json() == {"enabled": False}  # also off when big


def test_ocr_is_on_by_default_outside_low_memory_mode(app_client: TestClient) -> None:
    assert app_client.get("/api/settings/ocr").json() == {"enabled": True}
    assert app_client.put("/api/settings/ocr", json={"enabled": "x"}).status_code == 422


def peak_mb(work: Callable[[], object]) -> float:
    """What NumPy and OpenCV arrays take at most while `work` runs."""
    tracemalloc.start()
    try:
        work()
        return tracemalloc.get_traced_memory()[1] / MiB
    finally:
        tracemalloc.stop()


def test_image_work_stays_within_its_memory(tmp_path: Path) -> None:
    """A Zero 2 W leaves a job ~150 MB (reports/*_m34-zero2w-sim); a whole-array temporary put
    back into one of these takes half of that or more."""
    page(tmp_path / "p.tif", [Print(1240, 1000, 1800, 1200, 3, seed=1)], size=(2480, 3508))
    scans.make_preview(tmp_path / "p.tif", "p", 300)
    rgb = pyvips.Image.new_from_file(str(tmp_path / "p.preview.jpg")).numpy()
    full = imaging.open_image(tmp_path / "p.tif", access="random")
    assert peak_mb(lambda: imaging.detect(rgb, 100, full)) < 60  # 98 before m34
    photo = np.random.default_rng(0).random((1700, 2300, 3), np.float32)  # largest stats copy
    assert peak_mb(lambda: restore.pick_preset(photo)) < 140  # 334
    assert (
        peak_mb(lambda: restore.detect_dust((photo * 255).astype(np.uint8))) < 95
    )  # 380, 105 in v1.28.0


def test_low_memory_searches_faces_on_a_smaller_copy(low: None) -> None:
    seen: list[int] = []

    def rows(bgr: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
        seen.append(max(bgr.shape))
        return np.empty((0, 15), np.float32)

    faces.detect(pyvips.Image.black(3000, 2000, bands=3), rows)
    assert seen == [faces.DETECT_LEAN_SIDE]


def test_low_memory_fills_large_defects_without_migan(low: None) -> None:
    assert not restore._migan_ok()  # one run takes more memory than the board has


def test_low_memory_queues_no_first_benchmark(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imaging, "v2_ready", lambda: True)
    engine = app_client.app.state.engine  # type: ignore[attr-defined]

    def queued() -> int:
        with Session(engine) as s:
            return len(s.scalars(select(Job).where(Job.kind == KIND)).all())

    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    queue_first_benchmark(engine)
    assert queued() == 0
    state = app_client.get("/api/settings/orientation").json()
    assert (state["active"], state["benchmark"]) == ("v1", None)
    assert app_client.post("/api/settings/orientation/benchmark").status_code == 202  # by hand
    assert queued() == 1
    monkeypatch.setenv("IMMASCAN_ORIENTATION", "v2")  # the variable still wins
    assert app_client.get("/api/settings/orientation").json()["active"] == "v2"


def test_a_login_takes_its_turn_with_heavy_jobs(
    low: None, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One at a time, and who came first goes first: jobs in a row cannot keep a login out."""
    data_dir.mkdir()
    order: list[str] = []
    begun, finish = threading.Event(), threading.Event()

    def job() -> None:
        with lowmem.turn():
            begun.set()
            finish.wait(30)
            order.append("job")

    def then(name: str) -> None:
        with lowmem.turn():
            order.append(name)

    def waits_at_the_door() -> bool:
        with (data_dir / "memory.door").open("ab") as door:
            try:
                fcntl.flock(door, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    threads = [threading.Thread(target=job)]
    threads[0].start()
    assert begun.wait(30)
    with lowmem.turn(0.1):  # a login gives up waiting, not logging in
        assert order == []
    threads.append(threading.Thread(target=then, args=("login",)))
    threads[1].start()
    end = time.monotonic() + 30
    while not waits_at_the_door():
        assert time.monotonic() < end
    threads.append(threading.Thread(target=then, args=("next job",)))
    threads[2].start()
    finish.set()
    for thread in threads:
        thread.join()
    assert order == ["job", "login", "next job"]
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "0")
    with lowmem.turn(), lowmem.turn():  # off: nothing waits
        pass


def test_a_turn_that_cannot_lock_goes_ahead(low: None, data_dir: Path) -> None:
    with lowmem.turn(), lowmem.turn(or_busy=True):  # no data folder, so no lock file
        pass


@pytest.fixture
def held_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)


@needs_sface
def test_review_requests_take_their_turn_and_keep_nothing(
    low: None,
    held_jobs: None,
    app_client: TestClient,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the API process keeps is missing for the next job (4 of 4 renders were killed)."""
    photo = f"/api/photos/{add_photo(app_client, data_dir)}"
    box = {"box": FACE}
    face = app_client.post(f"{photo}/faces", json=box).json()["id"]
    look = {"enabled": True, "preset": "faded"}
    requests: list[tuple[str, str, Any]] = [
        ("GET", f"{photo}/colour/auto", None),
        ("GET", f"{photo}/colour/presets", None),
        ("POST", f"{photo}/colour/lut", look),
        ("POST", f"{photo}/colour/preview", look),
        ("POST", f"{photo}/faces", box),
        ("PATCH", f"/api/faces/{face}", box),
    ]
    caches: list[Any] = [restore._stats_copy, restore._preview_master]
    caches += [imaging._yunet, faces._load_sface]
    for method, url, body in requests:
        restore._params.cache_clear()
        res = app_client.request(method, url, json=body)
        assert res.is_success, (url, res.text)
        assert [c.cache_info().currsize for c in caches] == [0] * len(caches), url
    monkeypatch.setattr(auth, "ROOM_WAIT", 0.1)
    with lowmem.turn():  # a job runs
        for method, url, body in requests:
            res = app_client.request(method, url, json=body)
            assert (res.status_code, res.json()["detail"]) == (503, "app_busy"), url
            assert res.headers["Retry-After"]
        renamed = app_client.patch(f"/api/faces/{face}", json={"person_id": None})
        assert renamed.status_code == 200  # decodes nothing: does not wait


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool not installed here")
def test_a_room_ends_the_kept_exiftool(low: None) -> None:
    """40 MB, which a login needs while the export uploads."""
    with exiftool.keep():
        with lowmem.room():
            exiftool.run("-ver")
            assert exiftool._own.kept
        assert exiftool._own.kept is None


def test_logins_whose_wait_is_over_hash_one_by_one(
    low: None, app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """argon2 takes 64 MB and needs no password: a flood may neither add up nor lock others out."""
    real, lock, go = auth.hasher, threading.Lock(), threading.Event()
    most = running = 0

    class Hasher:
        def verify(self, stored: str, password: str) -> bool:
            nonlocal most, running
            with lock:
                running += 1
                most = max(most, running)
            try:
                go.wait(30)
                time.sleep(0.05)
                return real.verify(stored, password)
            finally:
                with lock:
                    running -= 1

    monkeypatch.setattr(auth, "hasher", Hasher())
    monkeypatch.setattr(lowmem, "LOGIN_WAIT", 0)
    codes: list[tuple[str, int]] = []

    def login(ip: str, password: str = "wrong password") -> httpx.Response:
        client = TestClient(app_client.app, client=(ip, 50000), headers=CSRF)
        return client.post("/api/login", json={"password": password})

    flood = [
        threading.Thread(target=lambda: codes.append(("flood", login("192.0.2.1").status_code)))
        for _ in range(auth.MAX_WAITING_PER_IP)
    ]
    user = threading.Thread(
        target=lambda: codes.append(("user", login("192.0.2.2", PASSWORD).status_code))
    )
    for thread in flood:
        thread.start()
    end = time.monotonic() + 30
    while auth._waiting["192.0.2.1"] < auth.MAX_WAITING_PER_IP:
        assert time.monotonic() < end
        time.sleep(0.01)
    turned_away = login("192.0.2.1")
    assert (turned_away.status_code, turned_away.json()["detail"]) == (503, "app_busy")
    limiter = app_client.app.state.limiter  # type: ignore[attr-defined]
    assert len(limiter._attempts["192.0.2.1"]) == auth.MAX_WAITING_PER_IP  # that one not counted
    user.start()
    go.set()
    for thread in [*flood, user]:
        thread.join()
    assert sorted(codes) == [("flood", 401), ("flood", 401), ("user", 204)]
    assert most == 1 and not auth._waiting


def test_an_export_takes_its_turn_per_photo_and_not_while_it_uploads(
    low: None, held_jobs: None, app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def free() -> bool:
        try:
            with lowmem.turn(0, or_busy=True):
                return True
        except lowmem.Busy:
            return False

    def make(data: Path, photo: Photo, q: object, dbq: object, tmp: Path, *rest: object) -> Path:
        seen.append(f"make {free()}")
        (tmp / "out.jpg").write_bytes(b"x")
        return tmp / "out.jpg"

    class Target:
        def exists(self, name: str) -> bool:
            return False

        def put(self, *args: object, **kwargs: object) -> str:
            seen.append(f"put {free()}")
            return "ref"

    monkeypatch.setattr(exports, "export_file", make)
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        s.add(scan := Scan(source="import", path="", width=1, height=1))
        s.flush()
        known = {"phash": "aa", "dhash": "bb", "embedding_model": embeddings.MODEL_ID}
        s.add(photo := Photo(scan_id=scan.id, index=0, rect={}, master_path="m.tif", **known))
        s.flush()
        row = Export(photo_id=photo.id)
        line = exports.Line(Target)  # type: ignore[arg-type]
        exports._send_one(s, Path(), line, row, {}, exports.DEFAULT_TEMPLATE, 90)
        s.rollback()
    assert seen == ["make False", "put True"]


def test_low_memory_mode_renders_no_photo_again(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fill differs (no MI-GAN), but switching the mode must not queue every such photo."""
    monkeypatch.setattr(restore, "_migan_there", lambda: True)
    (folder := data_dir / "photos" / "p").mkdir(parents=True)
    pyvips.Image.black(8, 8, bands=3).tiffsave(str(folder / "master.tif"))
    (folder / "dustmask.png").write_bytes(b"\x89PNG mask")
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0)
    photo.dust = {"enabled": True, "approved": True, "mask": True, "method": "auto"}
    keys = []
    for mode in "01":
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", mode)
        keys.append(restore.version_key(data_dir, photo))
    assert keys[0] == keys[1]
    monkeypatch.setattr(restore, "_migan_there", lambda: False)
    assert restore.version_key(data_dir, photo) != keys[0]


def test_heavy_kinds_exist() -> None:
    assert set(jobs.HANDLERS) >= lowmem.HEAVY


def test_platform_says_why(low: None, app_client: TestClient) -> None:
    body = app_client.get("/api/platform").json()["low_memory"]
    assert body["on"] is True and body["by"] == "env"
    assert body["memory_mb"] is None or body["memory_mb"] > 0


def test_without_a_zygote_low_memory_jobs_run_in_the_pool(
    low: None, app_client: TestClient
) -> None:
    """A test client's lifespan has threads: boot refuses to fork, the pool runs jobs (lean)."""
    assert zygote.running() is None
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.add(job := Job(kind="noop", payload={}))
        s.flush()
        job_id = job.id
    for _ in range(300):
        if app_client.get(f"/api/jobs/{job_id}").json()["status"] == "done":
            return
        time.sleep(0.05)
    raise AssertionError("job never ran")


def driver_env(data_dir: Path) -> dict[str, str]:
    return {
        **os.environ,
        "IMMASCAN_DATA": str(data_dir),
        "IMMASCAN_LOW_MEMORY": "1",
        "OPENBLAS_NUM_THREADS": "1",  # as the image's entrypoint sets it
    }


def drive(data_dir: Path, scenario: str) -> dict[str, object]:
    out = subprocess.run(
        [sys.executable, str(DRIVER), str(data_dir), scenario],
        env=driver_env(data_dir),
        capture_output=True,
        text=True,
        timeout=180,  # a hang fails the test
    )
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.splitlines()[-1])  # type: ignore[no-any-return]


def test_zygote_runs_jobs_survives_crashes_and_hands_over_the_env(data_dir: Path) -> None:
    got = drive(data_dir, "basic")
    result = [(j["kind"], j["status"], j["error"]) for j in got["jobs"]]  # type: ignore[attr-defined]
    assert result == [
        ("env", "done", None),
        ("die", "failed", "worker_crashed"),
        ("noop", "done", None),  # the next job still runs
        ("cached", "done", None),
        ("cached", "done", None),
        ("killed", "failed", "worker_crashed"),  # SIGKILL, as the OOM killer
        ("boom", "failed", "ValueError: nope"),
        ("lost", "failed", "job_lost"),  # JobError subclasses come back as themselves
        ("env", "done", None),
    ]
    notes = [line.split()[2] for line in got["notes"]]  # type: ignore[attr-defined]
    # env set after the zygote started reaches every child; a cached model is gone next job
    assert notes == ["set-after-start", "0", "0", "set-after-start"]
    assert got["alive"] is True  # crashed children leave the zygote running


def test_a_render_that_needs_too_much_fails_once(data_dir: Path) -> None:
    """Killed for its memory, as colour and dust on a large disc photo can be. The app lives, no
    start queues it again, the user may; the photo has a picture all the time."""
    got = drive(data_dir, "render")
    done, killed = ["done", None], ["failed", "worker_crashed"]
    assert got["steps"] == {
        "rendered": {"jobs": [done], "render": True, "shown": 200},
        "killed": {"jobs": [done, killed], "render": False, "shown": 200},
        "again": {"jobs": [done, killed], "render": False, "shown": 200},
        "dust off": {"jobs": [done, killed, ["queued", None]], "render": True, "shown": 200},
        "end": {"jobs": [done, killed, done], "render": True, "shown": 200},
    }
    assert got["renders"] == 3  # the first, the killed one, the retry
    assert got["alive"] is True


def test_again_comes_back_through_the_zygote(data_dir: Path) -> None:
    got = drive(data_dir, "again")
    assert [(j["status"], j["error"]) for j in got["jobs"]] == [("done", None)]  # type: ignore[attr-defined]
    assert len(got["notes"]) == 2  # type: ignore[arg-type]
    assert got["alive"] is True


def test_zygote_soak_of_mixed_jobs_never_hangs(data_dir: Path) -> None:
    got = drive(data_dir, "soak")
    rows = got["jobs"]
    assert len(rows) == 50  # type: ignore[arg-type]
    outcome = Counter((j["kind"], j["error"]) for j in rows)  # type: ignore[attr-defined]
    assert outcome == {
        ("sleepy", None): 10,
        ("noop", None): 10,
        ("boom", "ValueError: nope"): 5,
        ("die", "worker_crashed"): 5,
        ("cached", None): 5,
        ("env", None): 5,
        ("killed", "worker_crashed"): 5,
        ("lost", "job_lost"): 5,
    }
    assert all(j["status"] in ("done", "failed") for j in rows)  # type: ignore[attr-defined]
    assert got["alive"] is True


def test_a_failed_fork_fails_one_job_and_keeps_the_zygote(data_dir: Path) -> None:
    got = drive(data_dir, "fork_fails")
    result = [(j["status"], j["error"]) for j in got["jobs"]]  # type: ignore[attr-defined]
    assert result == [("failed", "worker_crashed"), ("done", None)]
    assert got["alive"] is True


def test_a_zygote_that_died_idle_costs_no_job(data_dir: Path) -> None:
    got = drive(data_dir, "zygote_dies")
    assert [j["status"] for j in got["jobs"]] == ["done"]  # type: ignore[attr-defined]
    assert got["alive"] is False  # it ran in the pool


def test_a_stop_waits_for_the_running_job(data_dir: Path) -> None:
    """The process must outlive its job: as a container's PID 1, its exit kills the job."""
    cmd = [sys.executable, str(DRIVER), str(data_dir), "stop"]
    # wait(), not run(): that would also wait for a child that holds the output pipes
    proc = subprocess.Popen(cmd, env=driver_env(data_dir), stdout=subprocess.DEVNULL)
    try:
        assert proc.wait(timeout=60) == 0
        notes = (data_dir / "notes.txt").read_text().splitlines()
        assert [n.split()[2] for n in notes] == ["started", "finished"]
    finally:
        proc.kill()


@pytest.mark.parametrize("error", [RuntimeError("did not receive acknowledgement"), OSError(24)])
@pytest.mark.parametrize("name", ["Pipe", "send"])
def test_every_failure_of_a_submit_reaches_the_future(
    monkeypatch: pytest.MonkeyPatch, name: str, error: Exception
) -> None:
    """A future left open would keep its job `running` and the dispatcher waiting for ever."""

    def fail(*args: object, **kwargs: object) -> None:
        raise error

    ctrl, theirs = zygote.Pipe()
    z = zygote.Zygote(0, ctrl)
    if name == "Pipe":
        monkeypatch.setattr(zygote, "Pipe", fail)
    else:
        monkeypatch.setattr(zygote.reduction, "send_handle", fail)
    with pytest.raises(type(error) if name == "Pipe" else BrokenProcessPool):
        z.submit(print).result(timeout=5)
    assert z.dead is (name == "send")
    ctrl.close()
    theirs.close()


def _children(pid: int) -> list[int]:
    return [int(c) for c in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]


def test_worker_container_forks_a_zygote_in_low_memory_mode(data_dir: Path) -> None:
    data_dir.mkdir()
    engine = make_engine(data_dir / "immascan.db")
    migrate(engine)
    with Session(engine) as s, s.begin():
        s.add(job := Job(kind="noop", payload={}))
        s.flush()
        job_id = job.id
    env = {**os.environ, "IMMASCAN_LOW_MEMORY": "1", "OPENBLAS_NUM_THREADS": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "immascan_api.worker"], env=env)
    try:
        for _ in range(300):
            with Session(engine) as s:
                if s.get_one(Job, job_id).status == "done":
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("worker never ran the job")
        (zyg,) = _children(proc.pid)  # the zygote, not a forkserver
        cmd = Path(f"/proc/{proc.pid}/cmdline").read_bytes()
        assert Path(f"/proc/{zyg}/cmdline").read_bytes() == cmd
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        for _ in range(50):  # it sees EOF and exits with its parent
            if not Path(f"/proc/{zyg}").exists():
                break
            time.sleep(0.1)
        else:
            raise AssertionError("zygote outlived the worker")
    finally:
        proc.kill()
        engine.dispose()
