import asyncio
import os
import shutil
import time
from pathlib import Path

import immascan_api.db
import pytest
from fastapi.testclient import TestClient
from immascan_api import auth, jobs
from immascan_api.config import Settings
from immascan_api.db import make_engine, migrate
from immascan_api.models import Dispatcher, Job
from sqlalchemy import func, inspect, select, text, true
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


def boom(payload: dict[str, object]) -> None:
    raise ValueError("nope")


def long_error(payload: dict[str, object]) -> None:
    raise ValueError("x" * 2000)


def slow(payload: dict[str, object]) -> None:
    time.sleep(1.5)


def die(payload: dict[str, object]) -> None:
    os._exit(1)  # simulates a segfaulting native lib


def sliced(payload: dict[str, object]) -> None:
    """Two slices: the first reports progress and gives the worker back."""
    first = Path(str(payload["log"]))
    if not first.exists():
        first.write_text("slice")
        jobs.report(payload, 0.5)
        raise jobs.Again


def record(payload: dict[str, object]) -> None:
    time.sleep(0.02)
    with open(str(payload["log"]), "a") as f:
        f.write(f"{payload['n']}\n")


def add_job(client: TestClient, **kw: object) -> str:
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        job = Job(**kw)
        s.add(job)
        s.flush()
        return job.id


def wait_for(client: TestClient, job_id: str, status: str) -> dict[str, object]:
    for _ in range(300):
        body: dict[str, object] = client.get(f"/api/jobs/{job_id}").json()
        if body["status"] == status:
            return body
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} never reached {status}: {body}")


def test_migration_creates_tables_with_pragmas(app_client: TestClient) -> None:
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    assert {"alembic_version", "jobs", "settings"} <= set(inspect(engine).get_table_names())
    assert [i["name"] for i in inspect(engine).get_indexes("jobs")] == ["jobs_status_id"]
    with engine.connect() as c:
        assert c.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert c.execute(text("PRAGMA busy_timeout")).scalar() == 5000


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ('raise RuntimeError("boom")', "boom"),
        (  # a child row without a parent: only foreign_key_check can catch it
            'op.execute("CREATE TABLE p (id INTEGER PRIMARY KEY)")\n'
            '    op.execute("CREATE TABLE c (p INTEGER REFERENCES p(id))")\n'
            '    op.execute("INSERT INTO c VALUES (1)")',
            "foreign key",
        ),
    ],
)
def test_failed_migration_leaves_schema_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, error: str
) -> None:
    src = Path(immascan_api.db.__file__).parent
    shutil.copytree(
        src / "migrations", tmp_path / "migrations", ignore=shutil.ignore_patterns("__pycache__")
    )
    versions = tmp_path / "migrations" / "versions"
    head = max(p.name[:4] for p in versions.glob("[0-9]*.py"))  # the real head, whatever it is
    (versions / "zz_bad.py").write_text(
        "import sqlalchemy as sa\nfrom alembic import op\n\n"
        f'revision = "bad"\ndown_revision = "{head}"\n\n\n'
        "def upgrade() -> None:\n"
        '    op.create_table("half", sa.Column("id", sa.Integer, primary_key=True))\n'
        f"    {body}\n"
    )
    engine = make_engine(tmp_path / "t.db")
    migrate(engine)  # the real migrations
    tables = set(inspect(engine).get_table_names())
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    with pytest.raises(Exception, match=error):
        migrate(engine)
    assert set(inspect(engine).get_table_names()) == tables
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == head
        assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1  # back on for app connections


def test_noop_job_runs_to_done(app_client: TestClient) -> None:
    job_id = add_job(app_client, kind="noop", payload={})
    body = wait_for(app_client, job_id, "done")
    assert body["progress"] == 1.0
    assert body["error"] is None
    assert body["started_at"] and str(body["finished_at"]).endswith("+00:00")
    assert body["id"] == job_id


def test_failing_job_records_error(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(jobs.HANDLERS, "boom", boom)
    body = wait_for(app_client, add_job(app_client, kind="boom", payload={}), "failed")
    assert body["error"] == "ValueError: nope"
    assert body["finished_at"]


def test_error_is_bounded_and_has_no_traceback(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(jobs.HANDLERS, "long", long_error)
    body = wait_for(app_client, add_job(app_client, kind="long", payload={}), "failed")
    error = str(body["error"])
    assert error.startswith("ValueError: xxx")
    assert len(error) == 500
    assert "Traceback" not in error


def test_jobs_need_a_session(anon_client: TestClient) -> None:
    r = anon_client.get("/api/jobs")
    assert (r.status_code, r.json()["detail"]) == (401, "not_authenticated")


def test_unknown_kind_fails(app_client: TestClient) -> None:
    body = wait_for(app_client, add_job(app_client, kind="nope", payload={}), "failed")
    assert body["error"] == "unknown_kind"


def test_crashed_worker_fails_job_and_pool_recovers(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(jobs.HANDLERS, "die", die)
    body = wait_for(app_client, add_job(app_client, kind="die", payload={}), "failed")
    assert body["error"] == "worker_crashed"
    wait_for(app_client, add_job(app_client, kind="noop", payload={}), "done")


def test_retry(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    job_id = add_job(app_client, kind="later", payload={})
    wait_for(app_client, job_id, "failed")
    monkeypatch.setitem(jobs.HANDLERS, "later", jobs.noop)
    r = app_client.post(f"/api/jobs/{job_id}/retry")
    assert r.status_code == 202
    assert r.json()["id"] == job_id
    done = wait_for(app_client, job_id, "done")
    assert done["error"] is None


def test_retry_rejects_non_failed_and_unknown(app_client: TestClient) -> None:
    job_id = add_job(app_client, kind="noop", payload={}, status="done")
    r = app_client.post(f"/api/jobs/{job_id}/retry")
    assert (r.status_code, r.json()["detail"]) == (409, "job_not_failed")
    r = app_client.post("/api/jobs/missing/retry")
    assert (r.status_code, r.json()["detail"]) == (404, "job_not_found")
    assert r.headers["content-type"] == "application/problem+json"
    assert app_client.get("/api/jobs/missing").status_code == 404


def test_list_is_newest_first_with_cursor(app_client: TestClient) -> None:
    ids = [add_job(app_client, kind="noop", payload={}, status="done") for _ in range(3)]
    page1 = app_client.get("/api/jobs", params={"limit": 2}).json()
    assert page1["worker"] is None  # the API runs every job itself
    assert [j["id"] for j in page1["items"]] == ids[:0:-1]
    page2 = app_client.get("/api/jobs", params={"limit": 2, "cursor": page1["next_cursor"]}).json()
    assert [j["id"] for j in page2["items"]] == ids[:1]
    assert page2["next_cursor"] is None


def test_running_jobs_requeued_on_start(data_dir: Path) -> None:
    from immascan_api.main import create_app

    data_dir.mkdir()
    engine = make_engine(data_dir / "immascan.db")
    migrate(engine)
    with Session(engine) as s, s.begin():
        job = Job(kind="noop", payload={}, status="running")  # left behind by a crash
        s.add(job)
        s.flush()
        job_id = job.id
    engine.dispose()
    with TestClient(create_app()) as c:
        with Session(c.app.state.engine) as s:  # type: ignore[attr-defined]
            c.cookies.set(auth.COOKIE, auth.issue(c.app.state.secret_key, auth.binding(s)))  # type: ignore[attr-defined]
        wait_for(c, job_id, "done")


def test_guard_refuses_db_outside_tmp() -> None:
    with pytest.raises(RuntimeError, match="outside"):
        make_engine(Path("/var/tmp/immascan-test.db"))


def test_shutdown_mid_job_leaves_it_running_then_requeues(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopping is dying as far as the DB knows: the job stays running, and the next start of the
    same role re-queues and runs it at once."""
    from immascan_api.main import create_app

    monkeypatch.setitem(jobs.HANDLERS, "slow", slow)
    with TestClient(create_app()) as c:
        job_id = add_job(c, kind="slow", payload={})
        for _ in range(200):
            with Session(c.app.state.engine) as s:  # type: ignore[attr-defined]
                if s.get(Job, job_id).status == "running":  # type: ignore[union-attr]
                    break
            time.sleep(0.05)
        else:
            raise AssertionError("job never started")
    engine = make_engine(data_dir / "immascan.db")
    with Session(engine) as s:  # interrupted: neither done nor failed
        job = s.get(Job, job_id)
        assert job is not None
        assert (job.status, job.finished_at, job.error) == ("running", None, None)
        first_owner = job.owner
    engine.dispose()
    monkeypatch.setitem(jobs.HANDLERS, "slow", jobs.noop)
    with TestClient(create_app()) as c:  # the next start re-queues and runs it
        for _ in range(200):
            with Session(c.app.state.engine) as s:  # type: ignore[attr-defined]
                if s.get(Job, job_id).status == "done":  # type: ignore[union-attr]
                    break
            time.sleep(0.05)
        else:
            raise AssertionError("job never finished after restart")
        with Session(c.app.state.engine) as s:  # type: ignore[attr-defined]
            assert s.get(Job, job_id).owner not in (None, first_owner)  # type: ignore[union-attr]


def fresh_db(data_dir: Path) -> Engine:
    data_dir.mkdir()
    engine = make_engine(data_dir / "immascan.db")
    migrate(engine)
    return engine


def test_two_dispatchers_run_every_job_exactly_once(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(jobs.HANDLERS, "record", record)
    engine = fresh_db(data_dir)
    log = data_dir / "runs.txt"
    with Session(engine) as s, s.begin():
        s.add_all(Job(kind="record", payload={"n": n, "log": str(log)}) for n in range(40))

    async def two() -> None:
        other = make_engine(data_dir / "immascan.db")  # a second process would have its own
        tasks = [
            asyncio.create_task(jobs.run_dispatcher(e, 2, role=r))
            for e, r in ((engine, "a"), (other, "b"))
        ]
        try:
            for _ in range(600):
                await asyncio.sleep(0.05)
                with Session(engine) as s:
                    if not s.scalar(select(func.count()).where(Job.status != "done")):
                        break
            else:
                raise AssertionError("jobs never finished")
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            other.dispose()

    asyncio.run(two())
    assert sorted(map(int, log.read_text().split())) == list(range(40))
    with Session(engine) as s:
        roles = {str(o).split(":")[0] for o in s.scalars(select(Job.owner))}
        assert roles == {"a", "b"}  # both took part
    engine.dispose()


def test_requeue_follows_beats_not_clocks(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another dispatcher's jobs go back only after its beat stood still for STALE_SECONDS of the
    watcher's monotonic clock; wall-clock jumps and long gaps with beats change nothing, scans go
    back only by the API's hand, and the dead run's late result is dropped."""
    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        s.add(Dispatcher(role="w", beat=1))
        heavy = Job(kind="noop", payload={}, status="running", owner="w:1")
        scan = Job(kind="scan", payload={}, status="running", owner="w:2")
        s.add_all([heavy, scan])
        s.flush()
        heavy_id, scan_id = heavy.id, scan.id
    clock = [1000.0]
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(jobs.time, "time", lambda: 4e9)  # the wall clock jumped decades ahead
    seen: dict[str, tuple[int, float]] = {}
    worker_admits = Job.kind.not_in(jobs.PINNED)

    def status(job_id: str) -> str:
        with Session(engine) as s:
            return s.get_one(Job, job_id).status

    def beat() -> None:
        with Session(engine) as s, s.begin():
            s.get_one(Dispatcher, "w").beat += 1

    jobs._tend(engine, "api", seen, worker_admits)
    for _ in range(5):  # long gaps, but `w` keeps beating
        clock[0] += 500
        beat()
        jobs._tend(engine, "api", seen, worker_admits)
    assert status(heavy_id) == status(scan_id) == "running"
    clock[0] += jobs.STALE_SECONDS - 1
    jobs._tend(engine, "api", seen, worker_admits)
    assert status(heavy_id) == "running"
    clock[0] += 1  # `w` silent for STALE_SECONDS now
    jobs._tend(engine, "api", seen, worker_admits)
    assert (status(heavy_id), status(scan_id)) == ("queued", "running")  # not the scan
    jobs._tend(engine, "api", seen, true())  # the API runs scans: it may
    assert status(scan_id) == "queued"
    with Session(engine) as s:
        assert s.get_one(Dispatcher, "api").beat == 9  # one per tick
    claimed = jobs._claim(engine, "api", true())
    assert claimed is not None and claimed[0] == heavy_id
    jobs._finish(engine, heavy_id, "w:1", "late")  # the dead run's result arrives after all
    with Session(engine) as s:
        job = s.get_one(Job, heavy_id)
        assert (job.status, job.owner, job.error) == ("running", claimed[3], None)
    engine.dispose()


def test_start_requeues_own_role_only(data_dir: Path) -> None:
    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        rows = [Job(kind="noop", payload={}, status="running", owner=o) for o in ("api:1", "w:1")]
        rows.append(Job(kind="noop", payload={}, status="running"))  # claimed before owners
        s.add_all(rows)
    jobs.requeue_own(engine, "w")
    jobs.requeue_own(engine, "worker")  # a role that is a prefix of nothing here
    with Session(engine) as s:
        assert [j.status for j in s.scalars(select(Job).order_by(Job.id))] == [
            "running", "queued", "running",
        ]  # fmt: skip
    jobs.requeue_own(engine, jobs.API)
    with Session(engine) as s:
        assert {j.status for j in s.scalars(select(Job))} == {"queued"}
    engine.dispose()


def test_locked_db_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.exc import OperationalError

    monkeypatch.setattr(jobs.time, "sleep", lambda s: None)
    calls = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        return "ok"

    assert jobs._retry(flaky) == "ok" and len(calls) == 3
    monkeypatch.setattr(jobs, "RETRY_SECONDS", 0.0)
    calls.clear()
    with pytest.raises(OperationalError):
        jobs._retry(flaky)  # out of time: the error goes up


def test_worker_mode_api_runs_only_scans(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from immascan_api.main import create_app

    monkeypatch.setenv("IMMASCAN_DISPATCH", "worker")
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    with TestClient(create_app()) as c:
        with Session(c.app.state.engine) as s:  # type: ignore[attr-defined]
            c.cookies.set(auth.COOKIE, auth.issue(c.app.state.secret_key, auth.binding(s)))  # type: ignore[attr-defined]
        heavy = add_job(c, kind="noop", payload={})
        wait_for(c, add_job(c, kind="scan", payload={}), "done")
        time.sleep(0.5)  # several polls
        assert c.get(f"/api/jobs/{heavy}").json()["status"] == "queued"  # left to the worker
        assert c.get("/api/jobs").json()["worker"] == "down"
        (data_dir / jobs.HEARTBEAT).touch()
        assert c.get("/api/jobs").json()["worker"] == "up"
        os.utime(data_dir / jobs.HEARTBEAT, (0, 0))
        assert c.get("/api/jobs").json()["worker"] == "down"


def test_worker_dispatcher_skips_pinned_kinds(data_dir: Path) -> None:
    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        s.add(Job(kind="scan", payload={}))
    assert jobs._claim(engine, "w", Job.kind.not_in(jobs.PINNED)) is None
    engine.dispose()


def test_dispatch_setting_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_DISPATCH", "both")
    with pytest.raises(ValueError, match="IMMASCAN_DISPATCH"):
        Settings.from_env()


def test_worker_env_drops_removed_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = {"OLD": "1"}
    monkeypatch.setattr(jobs.os, "environ", fake)
    jobs._set_env({"NEW": "2"})
    assert fake == {"NEW": "2"}


@pytest.mark.parametrize("kind", ["scan_split", "scan_crop"])
def test_retry_refuses_split_and_crop(app_client: TestClient, kind: str) -> None:
    """Replaying an old split would re-cut from stale boxes and drop the photos made since."""
    job_id = add_job(app_client, kind=kind, payload={"scan_id": "x"}, status="failed")
    r = app_client.post(f"/api/jobs/{job_id}/retry")
    assert (r.status_code, r.json()["detail"]) == (409, "job_not_retryable")


def test_worker_process_runs_jobs_beats_and_stops_on_sigterm(data_dir: Path) -> None:
    import signal
    import subprocess
    import sys

    worker = [sys.executable, "-m", "immascan_api.worker"]
    data_dir.mkdir()
    (data_dir / "immascan.db").touch()  # not migrated: the worker refuses it
    assert subprocess.run(worker, capture_output=True, timeout=60).returncode == 1
    engine = make_engine(data_dir / "immascan.db")
    migrate(engine)
    with Session(engine) as s, s.begin():
        heavy, scan = Job(kind="noop", payload={}), Job(kind="scan", payload={})
        s.add_all([heavy, scan])
        s.flush()
        heavy_id, scan_id = heavy.id, scan.id
    proc = subprocess.Popen(worker)
    try:
        for _ in range(300):
            with Session(engine) as s:
                if s.get(Job, heavy_id).status == "done":  # type: ignore[union-attr]
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("worker never ran the job")
        with Session(engine) as s:
            assert s.get(Job, scan_id).status == "queued"  # type: ignore[union-attr]
        assert (data_dir / jobs.HEARTBEAT).exists()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        # a newer API migrates the DB past this worker's head: it stops and exits non-zero
        started = time.time()
        proc = subprocess.Popen(worker)
        for _ in range(300):
            if (data_dir / jobs.HEARTBEAT).stat().st_mtime >= started:
                break
            time.sleep(0.1)
        with engine.begin() as c:
            c.execute(text("UPDATE alembic_version SET version_num = '9999'"))
        assert proc.wait(timeout=jobs.TICK_SECONDS + 20) == 1
    finally:
        proc.kill()
        engine.dispose()


def test_report_writes_progress_throttles_and_checks_ownership(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert jobs.report({}, 0.5) is True  # direct call without `_job`
    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        job = Job(kind="tile_region", payload={}, status="running", owner="api:1")
        s.add(job)
        s.flush()
        job_id = job.id
    clock = [100.0]
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])
    payload = {"_job": [job_id, "api:1"]}

    def progress() -> float:
        with Session(engine) as s:
            return s.get_one(Job, job_id).progress

    assert jobs.report(payload, 0.25) is True
    assert progress() == 0.25
    clock[0] += jobs.REPORT_SECONDS / 2
    assert jobs.report(payload, 0.6) is True  # throttled
    assert progress() == 0.25
    clock[0] += jobs.REPORT_SECONDS
    assert jobs.report(payload, 0.75) is True
    assert progress() == 0.75
    with Session(engine) as s, s.begin():
        s.get_one(Job, job_id).owner = "api:2"
    clock[0] += jobs.REPORT_SECONDS
    assert jobs.report(payload, 0.9) is False  # lost ownership
    assert progress() == 0.75
    engine.dispose()


def _authed_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from immascan_api.main import create_app

    monkeypatch.setenv("IMMASCAN_DISPATCH", "worker")
    c = TestClient(create_app())
    return c


def test_cancel_queued_job_is_not_claimed_or_requeued(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _authed_client(monkeypatch) as c:
        engine: Engine = c.app.state.engine  # type: ignore[attr-defined]
        with Session(engine) as s:
            c.cookies.set(auth.COOKIE, auth.issue(c.app.state.secret_key, auth.binding(s)))  # type: ignore[attr-defined]
        c.headers["X-ImmaScan"] = "1"
        job_id = add_job(c, kind="tile_region", payload={})
        r = c.post(f"/api/jobs/{job_id}/cancel")
        assert r.status_code == 200
        body = r.json()
        assert (body["status"], body["error"]) == ("failed", "cancelled")
        assert body["finished_at"] is not None
        with Session(engine) as s:
            assert s.get_one(Job, job_id).owner is None
        jobs.requeue_own(engine, jobs.API)
        jobs._tend(engine, "api", {}, true())
        assert jobs._claim(engine, "w", true()) is None
        with Session(engine) as s:
            row = s.get_one(Job, job_id)
            assert (row.status, row.error, row.owner) == ("failed", "cancelled", None)


def test_cancel_rejects_finished_non_cancellable_and_missing(app_client: TestClient) -> None:
    for status in ("done", "failed"):
        job_id = add_job(app_client, kind="tile_region", payload={}, status=status)
        r = app_client.post(f"/api/jobs/{job_id}/cancel")
        assert (r.status_code, r.json()["detail"]) == (409, "job_already_finished")
        assert r.headers["content-type"] == "application/problem+json"
    for kind in ("noop", "scan"):
        job_id = add_job(app_client, kind=kind, payload={}, status="running", owner="api:1")
        r = app_client.post(f"/api/jobs/{job_id}/cancel")
        assert (r.status_code, r.json()["detail"]) == (409, "job_not_cancellable")
        assert r.headers["content-type"] == "application/problem+json"
    r = app_client.post("/api/jobs/missing/cancel")
    assert (r.status_code, r.json()["detail"]) == (404, "job_not_found")
    assert r.headers["content-type"] == "application/problem+json"


def test_cancel_after_requeue_stops_old_and_new_runs(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 2: after a stale dispatcher's job is re-queued and claimed again, the old run
    stops on its next report, and cancelling the re-queued job stops the new run too."""
    clock = [1000.0]
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])
    with _authed_client(monkeypatch) as c:
        engine: Engine = c.app.state.engine  # type: ignore[attr-defined]
        with Session(engine) as s:
            c.cookies.set(auth.COOKIE, auth.issue(c.app.state.secret_key, auth.binding(s)))  # type: ignore[attr-defined]
        c.headers["X-ImmaScan"] = "1"
        with Session(engine) as s, s.begin():
            s.add(Dispatcher(role="w", beat=1))
            job = Job(kind="tile_region", payload={}, status="running", owner="w:1")
            s.add(job)
            s.flush()
            job_id = job.id
        seen: dict[str, tuple[int, float]] = {}
        jobs._tend(engine, "api", seen, true())
        clock[0] += jobs.STALE_SECONDS
        jobs._tend(engine, "api", seen, true())
        claimed = jobs._claim(engine, "api", true())
        assert claimed is not None and claimed[0] == job_id
        new_owner = claimed[3]
        assert jobs.report({"_job": [job_id, "w:1"]}, 0.4) is False  # old run stops
        assert jobs.report({"_job": [job_id, new_owner]}, 0.3) is True
        r = c.post(f"/api/jobs/{job_id}/cancel")
        assert r.status_code == 200
        assert (r.json()["status"], r.json()["error"]) == ("failed", "cancelled")
        clock[0] += jobs.REPORT_SECONDS
        assert jobs.report({"_job": [job_id, new_owner]}, 0.6) is False  # new run stops
        jobs.requeue_own(engine, "api")
        with Session(engine) as s:
            row = s.get_one(Job, job_id)
            assert (row.status, row.error, row.owner) == ("failed", "cancelled", None)


def test_list_filters_by_kind(app_client: TestClient) -> None:
    add_job(app_client, kind="noop", payload={}, status="done")
    t1 = add_job(app_client, kind="tile_region", payload={}, status="done")
    g1 = add_job(app_client, kind="geo_pack", payload={}, status="done")
    t2 = add_job(app_client, kind="tile_region", payload={}, status="done")
    page1 = app_client.get("/api/jobs", params={"kind": "tile_region", "limit": 1}).json()
    assert [j["id"] for j in page1["items"]] == [t2]
    assert page1["next_cursor"] == t2
    page2 = app_client.get(
        "/api/jobs", params={"kind": "tile_region", "limit": 1, "cursor": page1["next_cursor"]}
    ).json()
    assert [j["id"] for j in page2["items"]] == [t1]
    assert page2["next_cursor"] is None
    geo_page = app_client.get("/api/jobs", params={"kind": "geo_pack"}).json()
    assert [j["id"] for j in geo_page["items"]] == [g1]
    assert len(app_client.get("/api/jobs").json()["items"]) == 4


def test_list_filters_by_status_with_kind(app_client: TestClient) -> None:
    add_job(app_client, kind="noop", payload={}, status="done")
    f1 = add_job(app_client, kind="noop", payload={}, status="failed")
    add_job(app_client, kind="tile_region", payload={}, status="failed")
    page = app_client.get("/api/jobs", params={"status": "failed", "kind": "noop"}).json()
    assert [j["id"] for j in page["items"]] == [f1]
    assert app_client.get("/api/jobs", params={"status": "nope"}).status_code == 422


def test_report_ignores_locked_db_operational_error(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import OperationalError

    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        job = Job(kind="tile_region", payload={}, status="running", owner="api:1")
        s.add(job)
        s.flush()
        job_id = job.id
    clock = [200.0]
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])
    payload = {"_job": [job_id, "api:1"]}
    calls = 0
    real_execute = Session.execute

    def locked_execute(self: Session, *args: object, **kw: object) -> object:
        nonlocal calls
        calls += 1
        raise OperationalError("UPDATE", {}, Exception("database is locked"))

    monkeypatch.setattr(Session, "execute", locked_execute)
    assert jobs.report(payload, 0.4) is True
    assert calls == 1
    clock[0] += jobs.REPORT_SECONDS / 2
    assert jobs.report(payload, 0.45) is True
    assert calls == 1  # throttled after the failed write too
    monkeypatch.setattr(Session, "execute", real_execute)
    clock[0] += jobs.REPORT_SECONDS
    assert jobs.report(payload, 0.5) is True
    with Session(engine) as s:
        assert s.get_one(Job, job_id).progress == 0.5
    engine.dispose()


def test_retry_refuses_cancelled_job(app_client: TestClient) -> None:
    job_id = add_job(app_client, kind="tile_region", payload={}, status="failed", error="cancelled")
    r = app_client.post(f"/api/jobs/{job_id}/retry")
    assert (r.status_code, r.json()["detail"]) == (409, "job_cancelled")
    assert r.headers["content-type"] == "application/problem+json"
    body = app_client.get(f"/api/jobs/{job_id}").json()
    assert (body["status"], body["error"]) == ("failed", "cancelled")


def test_finish_skips_lost_warning_when_cancelled(
    data_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        job = Job(kind="tile_region", payload={}, status="failed", error="cancelled", owner=None)
        s.add(job)
        s.flush()
        job_id = job.id
    with caplog.at_level(logging.WARNING, logger="immascan_api.jobs"):
        jobs._finish(engine, job_id, "api:1", "cancelled", warn_lost=False)
    assert not caplog.records
    with caplog.at_level(logging.WARNING, logger="immascan_api.jobs"):
        jobs._finish(engine, job_id, "api:1", "late", warn_lost=True)
    assert any("taken for dead" in r.message for r in caplog.records)
    engine.dispose()


def test_complete_marks_done_and_finish_accepts_it(
    app_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    job_id = add_job(app_client, kind="tile_region", payload={}, status="running", owner="api:1")
    with Session(engine) as s, s.begin():
        assert jobs.complete(s, {}) is True
        assert jobs.complete(s, {"_job": [job_id, "api:1"]}) is True
        assert jobs.complete(s, {"_job": [job_id, "api:1"]}) is False  # already done
    r = app_client.post(f"/api/jobs/{job_id}/cancel")
    assert (r.status_code, r.json()["detail"]) == (409, "job_already_finished")
    with caplog.at_level(logging.WARNING, logger="immascan_api.jobs"):
        jobs._finish(engine, job_id, "api:1", None)
    assert not caplog.records
    body = app_client.get(f"/api/jobs/{job_id}").json()
    assert (body["status"], body["progress"], body["error"]) == ("done", 1.0, None)
    assert body["finished_at"] is not None


def test_a_crop_goes_first_and_low_priority_kinds_wait_for_the_rest(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _authed_client(monkeypatch) as c:
        engine: Engine = c.app.state.engine  # type: ignore[attr-defined]
        ocr_id = add_job(c, kind="photo_ocr", payload={"photo_id": "x"})
        later_id = add_job(c, kind="tile_region", payload={})
        crop_id = add_job(c, kind="scan_crop", payload={"scan_id": "x"})
        order = [jobs._claim(engine, "w", true())[0] for _ in range(3)]  # type: ignore[index]
        assert order == [crop_id, later_id, ocr_id]
        # videos after all that, whichever job works on them; those take turns
        videos = [
            add_job(c, kind="disc_import", payload={"last": True}),
            add_job(c, kind="video_scan", payload={}),
        ]
        ocr_id = add_job(c, kind="photo_ocr", payload={"photo_id": "y"})
        order = [jobs._claim(engine, "w", true())[0] for _ in range(3)]  # type: ignore[index]
        assert order == [ocr_id, *videos]


def test_a_job_remembers_for_its_next_slice(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _authed_client(monkeypatch) as c:
        engine: Engine = c.app.state.engine  # type: ignore[attr-defined]
        add_job(c, kind="tile_region", payload={"a": 1})
        for want in ({"a": 1}, {"a": 1, "b": 2}):
            job_id, _, payload, owner = jobs._claim(engine, "w", true())  # type: ignore[misc]
            assert payload == want
            with Session(engine) as s, s.begin():
                jobs.remember(s, payload | {"_job": [job_id, "w:other"]}, b=3)  # not its job
                jobs.remember(s, payload | {"_job": [job_id, owner]}, b=2)
            jobs._again(engine, job_id, owner)


def test_again_requeues_and_keeps_progress(data_dir: Path) -> None:
    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        s.add(job := Job(kind="noop", payload={}))
        s.flush()
        job_id = job.id
    first = jobs._claim(engine, "api", true())
    assert first is not None
    assert jobs.report({"_job": [job_id, first[3]]}, 0.4) is True
    jobs._again(engine, job_id, first[3])
    with Session(engine) as s:
        row = s.get_one(Job, job_id)
        assert (row.status, row.progress, row.error, row.finished_at) == ("queued", 0.4, None, None)
    second = jobs._claim(engine, "api", true())
    assert second is not None and second[0] == job_id
    jobs._again(engine, job_id, first[3])  # a lost owner changes nothing
    with Session(engine) as s:
        row = s.get_one(Job, job_id)
        assert (row.status, row.progress, row.owner) == ("running", 0.4, second[3])
    engine.dispose()


def test_again_through_the_pool_runs_to_done(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(jobs.HANDLERS, "sliced", sliced)

    def hook(db: Session, payload: dict[str, object]) -> None:
        raise AssertionError("Again is no failure")

    monkeypatch.setitem(jobs.ON_FAIL, "sliced", hook)
    log = tmp_path / "slices"
    body = wait_for(
        app_client, add_job(app_client, kind="sliced", payload={"log": str(log)}), "done"
    )
    assert (body["error"], body["progress"], log.exists()) == (None, 1.0, True)


def test_fresh_jobs_go_before_a_sliced_one_and_low_ones_last(data_dir: Path) -> None:
    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        low, sliced_ = Job(kind="photo_ocr", payload={}), Job(kind="noop", payload={})
        s.add_all([sliced_, low])
        s.flush()
        ids = {"sliced": sliced_.id, "low": low.id}
    first = jobs._claim(engine, "api", true())
    assert first is not None and first[0] == ids["sliced"]
    with Session(engine) as s, s.begin():
        s.add(fresh := Job(kind="noop", payload={}))
        s.flush()
        ids["fresh"] = fresh.id
    jobs._again(engine, first[0], first[3])
    order = [jobs._claim(engine, "api", true())[0] for _ in range(3)]  # type: ignore[index]
    assert order == [ids["fresh"], ids["sliced"], ids["low"]]
    engine.dispose()


def test_retry_runs_the_kinds_hook_in_its_transaction(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hook(db: Session, payload: dict[str, object]) -> None:
        db.add(Job(kind="hooked", payload=payload, status="done"))

    monkeypatch.setitem(jobs.ON_RETRY, "tile_region", hook)
    with _authed_client(monkeypatch) as c:
        engine: Engine = c.app.state.engine  # type: ignore[attr-defined]
        with Session(engine) as s:
            c.cookies.set(auth.COOKIE, auth.issue(c.app.state.secret_key, auth.binding(s)))  # type: ignore[attr-defined]
        c.headers["X-ImmaScan"] = "1"
        job_id = add_job(c, kind="tile_region", payload={"n": 1}, status="failed", progress=0.5)
        assert c.post(f"/api/jobs/{job_id}/retry").json()["status"] == "queued"
        assert c.post(f"/api/jobs/{job_id}/retry").status_code == 409  # no failed job: no hook
        with Session(engine) as s:
            assert s.scalars(select(Job.payload).where(Job.kind == "hooked")).all() == [{"n": 1}]
            assert s.get_one(Job, job_id).progress == 0.0


def test_sliced_jobs_take_turns_and_fresh_ones_go_first(data_dir: Path) -> None:
    engine = fresh_db(data_dir)

    def add() -> str:
        with Session(engine) as s, s.begin():
            s.add(job := Job(kind="noop", payload={}))
            s.flush()
            return job.id

    def turn() -> str:
        claimed = jobs._claim(engine, "api", true())
        assert claimed is not None
        slices.append(claimed[0])
        if slices.count(claimed[0]) < 3:
            jobs._again(engine, claimed[0], claimed[3])
        else:
            jobs._finish(engine, claimed[0], claimed[3], None)
        return claimed[0]

    slices: list[str] = []
    a, b = add(), add()
    assert [turn() for _ in range(4)] == [a, b, a, b]
    fresh = add()
    claimed = jobs._claim(engine, "api", true())
    assert claimed is not None and claimed[0] == fresh
    assert [turn() for _ in range(2)] == [a, b]
    assert jobs._claim(engine, "api", true()) is None
    engine.dispose()


@pytest.mark.parametrize("by", ["restart", "stale"])
def test_an_interrupted_job_does_not_wait_behind_a_backlog(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])
    engine = fresh_db(data_dir)
    with Session(engine) as s, s.begin():
        s.add(Dispatcher(role="w", beat=1))
        s.add(scan := Job(kind="scan", payload={}))
        s.flush()
        s.add_all(Job(kind="photo_render", payload={}) for _ in range(2))
        scan_id = scan.id
    claimed = jobs._claim(engine, "w", true())
    assert claimed is not None and claimed[0] == scan_id
    assert jobs.report({"_job": [scan_id, claimed[3]]}, 0.7) is True
    if by == "restart":
        jobs.requeue_own(engine, "w")
    else:
        seen: dict[str, tuple[int, float]] = {}
        jobs._tend(engine, "api", seen, true())
        clock[0] += jobs.STALE_SECONDS
        jobs._tend(engine, "api", seen, true())
    with Session(engine) as s:
        row = s.get_one(Job, scan_id)
        assert (row.status, row.started_at, row.progress) == ("queued", None, 0.0)
    again = jobs._claim(engine, "api", true())
    assert again is not None and again[0] == scan_id
    engine.dispose()
