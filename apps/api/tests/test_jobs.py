import os
import shutil
import time
from pathlib import Path

import immascan_api.db
import pytest
from fastapi.testclient import TestClient
from immascan_api import auth, jobs
from immascan_api.db import make_engine, migrate
from immascan_api.models import Job
from sqlalchemy import inspect, text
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
    (tmp_path / "migrations" / "versions" / "0005_bad.py").write_text(
        "import sqlalchemy as sa\nfrom alembic import op\n\n"
        'revision = "0005"\ndown_revision = "0004"\n\n\n'
        "def upgrade() -> None:\n"
        '    op.create_table("half", sa.Column("id", sa.Integer, primary_key=True))\n'
        f"    {body}\n"
    )
    engine = make_engine(tmp_path / "t.db")
    migrate(engine)  # the real migrations: head is 0004
    tables = set(inspect(engine).get_table_names())
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    with pytest.raises(Exception, match=error):
        migrate(engine)
    assert set(inspect(engine).get_table_names()) == tables
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0004"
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
