import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from immascan_api.config import Settings
from immascan_api.main import create_app
from pydantic import BaseModel


@pytest.fixture
def client() -> TestClient:
    app = create_app()

    class Body(BaseModel):
        n: int

    @app.post("/api/_echo")
    def echo(body: Body) -> Body:
        return body

    @app.get("/api/_boom")
    def boom() -> None:
        raise RuntimeError("secret detail")

    @app.get("/api/_teapot")
    def teapot() -> None:
        raise HTTPException(599, "odd_code")

    return TestClient(app, headers={"X-ImmaScan": "1"}, raise_server_exceptions=False)


def test_health(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": "dev"}
    monkeypatch.setenv("IMMASCAN_VERSION", "1.2.3")
    assert client.get("/api/health").json()["version"] == "1.2.3"


def test_unknown_route_is_problem_json(client: TestClient) -> None:
    r = client.get("/api/nope")
    assert r.status_code == 404
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json() == {"type": "about:blank", "title": "Not Found", "status": 404}


def test_validation_error_is_problem_json(client: TestClient) -> None:
    r = client.post("/api/_echo", json={"n": "hunter2"})
    assert r.status_code == 422
    assert r.headers["content-type"] == "application/problem+json"
    # no msg/input/ctx: inputs (passwords) must not be echoed back
    assert r.json() == {
        "type": "about:blank",
        "title": "Unprocessable Content",
        "status": 422,
        "errors": [{"loc": ["body", "n"], "type": "int_parsing"}],
    }


def test_unhandled_exception_is_problem_json_without_details(client: TestClient) -> None:
    r = client.get("/api/_boom")
    assert r.status_code == 500
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json() == {
        "type": "about:blank",
        "title": "Internal Server Error",
        "status": 500,
        "detail": "internal_error",
    }


def test_non_standard_status_does_not_crash_problem_handler(client: TestClient) -> None:
    r = client.get("/api/_teapot")
    assert r.status_code == 599
    assert r.json()["detail"] == "odd_code"


def test_bad_int_env_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_WORKERS", "eighty")
    with pytest.raises(ValueError, match="IMMASCAN_WORKERS"):
        Settings.from_env()


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("DATA", "WORKERS", "VERSION"):
        monkeypatch.delenv(f"IMMASCAN_{k}", raising=False)
    s = Settings.from_env()
    assert (str(s.data), s.workers, s.version) == ("/data", 1, "dev")


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_WORKERS", "3")
    monkeypatch.setenv("IMMASCAN_VERSION", "0.1.0")
    s = Settings.from_env()
    assert (s.workers, s.version) == (3, "0.1.0")


def test_docs_and_schema_are_off(client: TestClient) -> None:
    assert [client.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [404] * 3
