import pytest
from fastapi.testclient import TestClient
from immascan_model_runner.main import create_app


def test_health() -> None:
    assert TestClient(create_app()).get("/health").json() == {"status": "ok"}


def test_info(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_MODEL", "demo")
    r = TestClient(create_app()).get("/info")
    assert r.json() == {"id": "demo", "ready": False, "kind": None, "licence": None}
