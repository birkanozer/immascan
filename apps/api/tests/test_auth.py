import logging
import re
import stat
import threading
import time
from pathlib import Path

import pytest
from conftest import CSRF, PASSWORD, reader
from fastapi.testclient import TestClient
from immascan_api import auth
from immascan_api.main import create_app
from immascan_api.models import Setting
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

COOKIE = auth.COOKIE
STRONG = {"password": PASSWORD}


def detail(r: object) -> str:
    return r.json()["detail"]  # type: ignore[attr-defined, no-any-return]


def setup(c: TestClient) -> None:
    assert c.post("/api/setup", json=STRONG, headers=CSRF).status_code == 204


def mint(c: TestClient, ttl: int = auth.SESSION_SECONDS, key: bytes | None = None) -> str:
    """A session cookie bound to the current password and generation."""
    with Session(c.app.state.engine) as s:  # type: ignore[attr-defined]
        binding = auth.binding(s)
    return auth.issue(key or c.app.state.secret_key, binding, ttl)  # type: ignore[attr-defined]


def login(c: TestClient, password: str = PASSWORD) -> int:
    return c.post("/api/login", json={"password": password}, headers=CSRF).status_code


def test_setup_state_and_once_only(anon_client: TestClient) -> None:
    assert anon_client.get("/api/setup").json() == {"password_set": False}
    r = anon_client.post("/api/setup", json={"password": "short"}, headers=CSRF)
    assert (r.status_code, detail(r)) == (422, "password_too_short")
    assert anon_client.get("/api/setup").json() == {"password_set": False}
    r = anon_client.post("/api/setup", json=STRONG, headers=CSRF)
    assert r.status_code == 204
    assert COOKIE not in anon_client.cookies  # setup does not log in
    assert anon_client.get("/api/setup").json() == {"password_set": True}
    r = anon_client.post("/api/setup", json={"password": "another one"}, headers=CSRF)
    assert (r.status_code, detail(r)) == (409, "password_already_set")
    assert login(anon_client, "another one") == 401
    assert login(anon_client) == 204


def test_password_is_stored_as_argon2id_hash(anon_client: TestClient) -> None:
    setup(anon_client)
    with Session(anon_client.app.state.engine) as s:  # type: ignore[attr-defined]
        stored = s.get(Setting, "password_hash")
        assert stored is not None
        assert stored.value.startswith("$argon2id$")
        assert PASSWORD not in stored.value


def test_login_ok_sets_hardened_cookie(anon_client: TestClient) -> None:
    setup(anon_client)
    r = anon_client.post("/api/login", json=STRONG, headers=CSRF)
    assert r.status_code == 204
    cookie = r.headers["set-cookie"].lower()
    assert f"{COOKIE}=" in cookie
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "max-age=2592000" in cookie
    assert "secure" not in cookie  # plain http


def test_cookie_is_secure_over_https() -> None:
    with TestClient(create_app(), base_url="https://testserver") as https:
        setup(https)
        r = https.post("/api/login", json=STRONG, headers=CSRF)
    assert "secure" in r.headers["set-cookie"].lower()


def test_login_failures(anon_client: TestClient) -> None:
    r = anon_client.post("/api/login", json=STRONG, headers=CSRF)  # nothing set yet
    assert (r.status_code, detail(r)) == (401, "invalid_password")
    setup(anon_client)
    r = anon_client.post("/api/login", json={"password": "wrong password"}, headers=CSRF)
    assert (r.status_code, detail(r)) == (401, "invalid_password")
    assert COOKIE not in anon_client.cookies


def test_rate_limit_blocks_after_five_failures_then_recovers(
    anon_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup(anon_client)
    clock = [1000.0]
    monkeypatch.setattr(auth, "monotonic", lambda: clock[0])
    for _ in range(5):
        assert login(anon_client, "wrong password") == 401
    r = anon_client.post("/api/login", json=STRONG, headers=CSRF)  # right password, still blocked
    assert (r.status_code, detail(r)) == (429, "rate_limited")
    assert 1 <= int(r.headers["retry-after"]) <= 60
    clock[0] += 61
    assert login(anon_client) == 204


def test_successful_login_does_not_count_as_failure(anon_client: TestClient) -> None:
    setup(anon_client)
    for _ in range(8):
        assert login(anon_client) == 204


def test_csrf_header_required_on_state_changing_requests(anon_client: TestClient) -> None:
    for path, body in (("/api/setup", STRONG), ("/api/login", STRONG), ("/api/logout", None)):
        r = anon_client.post(path, json=body)
        assert (r.status_code, detail(r)) == (403, "csrf_header_missing"), path
    r = anon_client.post("/api/setup", json=STRONG, headers={"X-ImmaScan": "0"})
    assert r.status_code == 403
    assert anon_client.get("/api/setup").status_code == 200  # reads need no header
    assert anon_client.get("/api/health").status_code == 200


def test_csrf_checked_on_protected_routes(app_client: TestClient) -> None:
    r = app_client.post("/api/jobs/x/retry", headers={"X-ImmaScan": ""})
    assert (r.status_code, detail(r)) == (403, "csrf_header_missing")


def test_protected_routes_need_a_session(anon_client: TestClient) -> None:
    for method, path in (
        ("GET", "/api/jobs"),
        ("GET", "/api/jobs/x"),
        ("POST", "/api/jobs/x/retry"),
        ("GET", "/api/session"),
        ("POST", "/api/logout"),
    ):
        r = anon_client.request(method, path, headers=CSRF)
        assert (r.status_code, detail(r)) == (401, "not_authenticated"), path
        assert r.headers["content-type"] == "application/problem+json"


def test_session_probe(app_client: TestClient) -> None:
    r = app_client.get("/api/session")
    assert (r.status_code, r.json()) == (200, {"authenticated": True})


def test_forged_tampered_and_expired_cookies_are_rejected(anon_client: TestClient) -> None:
    key: bytes = anon_client.app.state.secret_key  # type: ignore[attr-defined]
    good = mint(anon_client)
    exp, sig = good.split(".")
    bad = (
        "",
        "garbage",
        f"{int(exp) + 1000}.{sig}",  # extended expiry, old signature
        f"{exp}.{'0' * len(sig)}",
        mint(anon_client, key=b"x" * 32),  # signed with another key
        mint(anon_client, ttl=-1),  # expired
    )
    for value in bad:
        anon_client.cookies.set(COOKIE, value)
        assert anon_client.get("/api/session").status_code == 401, value
    anon_client.cookies.set(COOKIE, good)
    assert anon_client.get("/api/session").status_code == 200
    assert key  # the key never leaves the app


def test_non_ascii_cookie_values_are_invalid_not_errors() -> None:
    key = b"k" * 32
    for value in ("é.é", "²." + "a" * 64, "٣.abc", ".", "1.2.3"):
        assert not auth.valid(key, "0:", value)
    assert auth.valid(key, "0:", auth.issue(key, "0:"))


def test_logout_ends_the_session(app_client: TestClient) -> None:
    assert app_client.post("/api/logout").status_code == 204
    assert COOKIE not in app_client.cookies
    assert app_client.get("/api/session").status_code == 401


def test_logout_revokes_every_existing_cookie(app_client: TestClient) -> None:
    copied = app_client.cookies[COOKIE]  # e.g. stolen before the user logged out
    other = mint(app_client)  # a second device
    assert app_client.post("/api/logout").status_code == 204
    for value in (copied, other):
        app_client.cookies.set(COOKIE, value)
        assert app_client.get("/api/session").status_code == 401
    assert login(app_client) == 204  # a fresh login works and gets the new generation
    assert app_client.get("/api/session").status_code == 200


def test_generation_bump_rejects_earlier_cookies(app_client: TestClient) -> None:
    old = mint(app_client)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.merge(Setting(key=auth.GENERATION_KEY, value=41))
    new = mint(app_client)
    app_client.cookies.clear()  # drop the fixture's login cookie so only the one under test is sent
    app_client.cookies.set(COOKIE, old)
    assert app_client.get("/api/session").status_code == 401
    app_client.cookies.set(COOKIE, new)
    assert app_client.get("/api/session").status_code == 200


def test_password_change_rejects_earlier_cookies(app_client: TestClient) -> None:
    old = mint(app_client)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.merge(Setting(key=auth.PASSWORD_KEY, value=auth.hasher.hash("brand new password")))
    app_client.cookies.clear()
    app_client.cookies.set(COOKIE, old)
    assert app_client.get("/api/session").status_code == 401


def test_concurrent_setup_has_exactly_one_winner(
    anon_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = auth.hasher

    class SlowHasher:
        def hash(self, password: str) -> str:
            time.sleep(0.3)  # both requests are past the "already set" check before either commits
            return real.hash(password)

    monkeypatch.setattr(auth, "hasher", SlowHasher())
    codes: list[int] = []
    barrier = threading.Barrier(2)

    def attempt(password: str) -> None:
        barrier.wait()
        codes.append(
            anon_client.post("/api/setup", json={"password": password}, headers=CSRF).status_code
        )

    threads = [threading.Thread(target=attempt, args=(f"password number {n}",)) for n in "ab"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [204, 409]
    with Session(anon_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.query(Setting).filter_by(key=auth.PASSWORD_KEY).count() == 1


def test_every_api_route_needs_a_session_except_the_public_ones(anon_client: TestClient) -> None:
    """A router added later that forgets require_session fails here."""
    public = {
        ("/api/health", "get"),
        ("/api/setup", "get"),
        ("/api/setup", "post"),
        ("/api/login", "post"),
        ("/api/agent/pair", "post"),  # needs a pairing code
    }
    # openapi_url is off, but the schema is still built in-process; it lists every route
    routes = {
        (path, method)
        for path, item in anon_client.app.openapi()["paths"].items()  # type: ignore[attr-defined]
        for method in item
    }
    assert public <= routes  # the allow-list names real routes
    assert {("/api/jobs", "get"), ("/api/scanners", "get"), ("/api/scans", "post")} <= routes
    agent = {(p, m) for p, m in routes - public if p.startswith("/api/agent/")}
    assert ("/api/agent/poll", "post") in agent
    for path, method in sorted(agent):  # a reader's key instead of a session
        url = re.sub(r"\{\w+\}", "0", path)
        r = reader(anon_client).request(method, url)
        assert (r.status_code, r.json()["detail"]) == (401, "agent_unknown"), (method, path)
    for path, method in sorted(routes - public - agent):
        url = re.sub(r"\{\w+\}", "x", path)  # any path parameter; the guard runs before lookup
        r = anon_client.request(method, url, headers=CSRF)  # session check runs before the body
        assert (r.status_code, r.json()["detail"]) == (401, "not_authenticated"), (method, path)


def test_limiter_is_per_ip_and_drops_idle_entries() -> None:
    limiter = auth.RateLimiter()
    stamps = [limiter.start("1.1.1.1") for _ in range(auth.MAX_FAILURES)]
    limiter.start("2.2.2.2")  # another client is unaffected
    with pytest.raises(HTTPException, match="429"):
        limiter.start("1.1.1.1")
    for stamp in stamps:
        limiter.forgive("1.1.1.1", stamp)
    assert "1.1.1.1" not in limiter._attempts


def test_secret_key_created_0600_and_stable(data_dir: object) -> None:
    path = data_dir / "secret.key"  # type: ignore[operator]
    with TestClient(create_app()) as c:
        first = path.read_bytes()
        key = c.app.state.secret_key  # type: ignore[attr-defined]
    assert len(first) == 32
    assert key == first
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with TestClient(create_app()):
        assert path.read_bytes() == first


def test_secret_key_with_loose_permissions_is_tightened(
    data_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data_dir.mkdir()
    path = data_dir / "secret.key"
    path.write_bytes(b"k" * 32)
    path.chmod(0o644)
    with caplog.at_level(logging.WARNING):
        assert auth.load_secret_key(path) == b"k" * 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "permissions" in caplog.text
    assert "kkkk" not in caplog.text
    assert [p.name for p in data_dir.iterdir()] == ["secret.key"]  # no temp file left behind


def test_secret_key_creation_leaves_no_temp_file(data_dir: Path) -> None:
    data_dir.mkdir()
    auth.load_secret_key(data_dir / "secret.key")
    assert [p.name for p in data_dir.iterdir()] == ["secret.key"]


def test_wrong_sized_secret_key_is_refused(data_dir: object) -> None:
    data_dir.mkdir()  # type: ignore[attr-defined]
    (data_dir / "secret.key").write_bytes(b"short")  # type: ignore[operator]
    with pytest.raises(RuntimeError, match=r"secret\.key"), TestClient(create_app()):
        pass
