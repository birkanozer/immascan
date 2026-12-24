import hashlib
import logging
import stat
from pathlib import Path
from typing import Any

import pytest
from conftest import CSRF, reader
from fastapi.testclient import TestClient
from immascan_api import agents, auth
from immascan_api.main import create_app
from immascan_api.models import Agent, Disc
from sqlalchemy import select
from sqlalchemy.orm import Session

POLL = {"protocol": 1, "version": "1.0", "drives": []}


def drive(**kw: Any) -> dict[str, Any]:
    return {"id": "sr0", "model": "Fake DVD", "state": "ready"} | kw


def new_code(client: TestClient) -> str:
    return str(client.post("/api/agents/code").json()["code"])


def pair(client: TestClient, code: str, protocol: int = 1) -> Any:
    body = {"code": code, "host": "desktop", "version": "1.0", "protocol": protocol}
    return client.post("/api/agent/pair", json=body)


def add_disc(client: TestClient, **kw: Any) -> str:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        disc = Disc(media="dvd", info={}, sector_bytes=2048, sectors=100, **kw)
        s.add(disc)
        s.commit()
        return disc.id


def agent_id(client: TestClient, name: str = "desktop") -> str:
    items = client.get("/api/agents").json()["items"]
    return str(next(a["id"] for a in items if a["name"] == name))


def test_pair_then_poll(app_client: TestClient) -> None:
    r = pair(reader(app_client), new_code(app_client).lower())  # typed in lower case
    assert r.status_code == 200
    assert r.json()["name"] == "desktop"
    a = reader(app_client, r.json()["key"])
    r = a.post("/api/agent/poll", json=POLL | {"drives": [drive()]})
    assert r.status_code == 200
    assert r.json() == {"want": [], "poll_s": 5, "gone": []}
    server, desktop = app_client.get("/api/agents").json()["items"]
    assert (server["builtin"], server["online"], server["last_seen"]) == (True, False, None)
    assert (desktop["builtin"], desktop["online"], desktop["outdated"]) == (False, True, False)
    assert desktop["drives"] == [
        {
            "id": "sr0", "model": "Fake DVD", "state": "ready", "disc_id": None, "error": None,
            "films": False,
        }
    ]  # fmt: skip
    assert a.post("/api/agent/poll", json=POLL | {"drives": [drive()], "films": True}).is_success
    assert app_client.get("/api/agents").json()["items"][1]["drives"][0]["films"]


def test_agent_goes_offline_when_it_stops_polling(
    app_client: TestClient, agent: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent.post("/api/agent/poll", json=POLL)
    clock = agents.monotonic()
    monkeypatch.setattr(agents, "monotonic", lambda: clock + 16)
    assert app_client.get("/api/agents").json()["items"][1]["online"] is False


def test_code_is_single_use(app_client: TestClient) -> None:
    code, a = new_code(app_client), reader(app_client)
    assert pair(a, code).status_code == 200
    r = pair(a, code)
    assert (r.status_code, r.json()["detail"]) == (403, "pairing_code_invalid")


def test_code_expires(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    code = new_code(app_client)
    clock = agents.monotonic()
    monkeypatch.setattr(agents, "monotonic", lambda: clock + 601)
    assert pair(reader(app_client), code).json()["detail"] == "pairing_code_invalid"


def test_five_wrong_codes_kill_it(app_client: TestClient) -> None:
    code = new_code(app_client)
    for _ in range(5):
        assert pair(reader(app_client), "AAAAAAAA").status_code == 403
    assert pair(reader(app_client), code).status_code == 429  # the login limiter, per address
    r = pair(reader(app_client, ip="127.0.0.2"), code)
    assert (r.status_code, r.json()["detail"]) == (403, "pairing_code_invalid")


def test_revoked_agent_gets_401(app_client: TestClient, agent: TestClient) -> None:
    aid = agent_id(app_client)
    disc = add_disc(app_client, identity="a", want="read", want_agent=aid, want_drive="sr0")
    assert app_client.delete(f"/api/agents/{aid}").status_code == 204
    r = agent.post("/api/agent/poll", json=POLL)
    assert (r.status_code, r.json()["detail"]) == (401, "agent_unknown")
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.get_one(Disc, disc).want is None  # not stuck waiting for a reader that is gone


def test_builtin_agent_cannot_be_removed(app_client: TestClient) -> None:
    r = app_client.delete(f"/api/agents/{agent_id(app_client, 'Server')}")
    assert (r.status_code, r.json()["detail"]) == (409, "agent_builtin")


def test_rename(app_client: TestClient, agent: TestClient) -> None:
    r = app_client.patch(f"/api/agents/{agent_id(app_client)}", json={"name": " Study "})
    assert r.json()["name"] == "Study"
    assert app_client.patch("/api/agents/nope", json={"name": "x"}).status_code == 404


def test_key_only_as_hash_in_db_and_never_in_logs(
    app_client: TestClient, data_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    code = new_code(app_client)
    key = pair(reader(app_client), code).json()["key"]
    reader(app_client, key).post("/api/agent/poll", json=POLL)
    reader(app_client, key + "x").post("/api/agent/poll", json=POLL)
    builtin = (data_dir / "ripper" / "key").read_text()
    db = b"".join(p.read_bytes() for p in data_dir.glob("immascan.db*"))
    assert hashlib.sha256(key.encode()).hexdigest().encode() in db
    for secret in (key, builtin):
        assert secret.encode() not in db
        assert secret not in caplog.text
    assert code not in caplog.text


@pytest.mark.parametrize(
    ("ip", "local"),
    [
        ("8.8.8.8", False),
        ("2001:4860:4860::8888", False),
        ("::ffff:8.8.8.8", False),
        ("testclient", False),  # not an address at all
        ("10.1.2.3", True),  # leak-scan: allow
        ("::ffff:127.0.0.1", True),
        ("::1", True),
        ("fd12::1", True),
        ("100.64.0.7", True),
    ],
)
def test_public_address_refused(agent: TestClient, ip: str, local: bool) -> None:
    a = TestClient(agent.app, client=(ip, 50000), headers=dict(agent.headers))
    r = a.post("/api/agent/poll", json=POLL)
    assert r.status_code == (200 if local else 403)
    if not local:
        assert r.json()["detail"] == "agent_not_local"
        assert pair(a, "AAAAAAAA").json()["detail"] == "agent_not_local"


@pytest.mark.parametrize(
    ("forwarded", "status"),
    [
        ("100.64.0.7", 200),
        ("127.0.0.1, ::1", 200),
        ("8.8.8.8", 403),
        ("127.0.0.1, 8.8.8.8", 403),
        ("8.8.8.8, 127.0.0.1", 403),
        ("unknown", 403),
        ("", 403),
    ],
)
def test_public_client_behind_a_proxy_refused(
    app_client: TestClient, agent: TestClient, forwarded: str, status: int
) -> None:
    headers = {"X-Forwarded-For": forwarded}
    r = agent.post("/api/agent/poll", json=POLL, headers=headers)
    assert r.status_code == status
    if status == 403:
        assert r.json()["detail"] == "agent_not_local"
        body = {"code": new_code(app_client), "host": "h", "version": "1", "protocol": 1}
        r = reader(app_client).post("/api/agent/pair", json=body, headers=headers)
        assert r.json()["detail"] == "agent_not_local"


def test_every_forwarded_header_counts(agent: TestClient) -> None:
    headers = [("X-Forwarded-For", "127.0.0.1"), ("X-Forwarded-For", "8.8.8.8")]
    headers += list(agent.headers.items())
    assert agent.post("/api/agent/poll", json=POLL, headers=headers).status_code == 403


def test_old_protocol_gets_426_and_shows_outdated(
    app_client: TestClient, agent: TestClient
) -> None:
    r = agent.post("/api/agent/poll", json=POLL | {"protocol": 0})
    assert (r.status_code, r.json()["detail"]) == (426, "agent_outdated")
    assert app_client.get("/api/agents").json()["items"][1]["outdated"] is True
    assert pair(reader(app_client), new_code(app_client), protocol=0).status_code == 426


def test_session_cookie_does_not_open_agent_routes(app_client: TestClient) -> None:
    a = reader(app_client)
    a.cookies = app_client.cookies
    assert a.get("/api/session").status_code == 200
    assert a.post("/api/agent/poll", json=POLL).json()["detail"] == "agent_unknown"


def test_agent_key_does_not_open_user_routes(agent: TestClient) -> None:
    for path in ("/api/agents", "/api/jobs"):
        assert agent.get(path).json()["detail"] == "not_authenticated"
    assert agent.post("/api/agents/code").status_code == 401


def test_poll_returns_want_for_this_agent_only(app_client: TestClient, agent: TestClient) -> None:
    mine, other = agent_id(app_client), agent_id(app_client, "Server")
    disc = add_disc(
        app_client, identity="a", want="read", want_agent=mine, want_drive="sr0", run="r1"
    )
    add_disc(app_client, identity="b", want="read", want_agent=other, want_drive="sr0", run="r2")
    add_disc(app_client, identity="c")
    r = agent.post("/api/agent/poll", json=POLL)
    assert r.json()["want"] == [{"drive": "sr0", "disc_id": disc, "mode": "read", "run": "r1"}]
    assert r.json()["poll_s"] == 1


def test_disc_in_the_drive_comes_before_one_that_waits(
    app_client: TestClient, agent: TestClient
) -> None:
    mine = agent_id(app_client)
    a, b = (
        add_disc(app_client, identity=i, want="read", want_agent=mine, want_drive="sr0", run=i)
        for i in "ab"
    )
    for here, away in ((a, b), (b, a)):
        body = POLL | {"drives": [drive(disc_id=here)]}
        want = agent.post("/api/agent/poll", json=body).json()["want"]
        assert [w["disc_id"] for w in want] == [here, away]


def test_builtin_key_survives_restart(data_dir: Path) -> None:
    key_file = data_dir / "ripper" / "key"
    keys, ids = [], []
    for _ in range(2):
        with TestClient(create_app(), headers=CSRF) as c:
            keys.append(key_file.read_text())
            assert reader(c, keys[-1]).post("/api/agent/poll", json=POLL).status_code == 200
            with Session(c.app.state.engine) as s:  # type: ignore[attr-defined]
                ids.append(s.scalars(select(Agent.id)).all())
    assert keys[0] == keys[1]
    assert ids[0] == ids[1]
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_empty_key_file_is_refused(data_dir: Path) -> None:
    (data_dir / "ripper").mkdir(parents=True)
    (data_dir / "ripper" / "key").touch(0o600)
    with pytest.raises(RuntimeError), TestClient(create_app()):
        pass
    assert auth.private_file(data_dir / "ripper" / "key", b"new") == b""  # never overwritten
