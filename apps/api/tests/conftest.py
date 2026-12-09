from collections.abc import Iterator
from pathlib import Path
from typing import Any

import immascan_api.db
import pytest
from fastapi.testclient import TestClient
from immascan_api.main import create_app
from sqlalchemy import URL, create_engine


@pytest.fixture(autouse=True)
def data_dir(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Every test gets its own data dir; no engine may point outside pytest's tmp area."""
    root = tmp_path_factory.getbasetemp().resolve()

    def guarded(url: URL, **kw: Any) -> Any:
        if not Path(url.database or "").resolve().is_relative_to(root):
            raise RuntimeError(f"tests must not touch a DB outside {root}: {url.database}")
        return create_engine(url, **kw)

    monkeypatch.setattr(immascan_api.db, "create_engine", guarded)
    monkeypatch.setenv("IMMASCAN_DATA", str(tmp_path / "data"))
    return tmp_path / "data"


CSRF = {"X-ImmaScan": "1"}
PASSWORD = "correct horse"


@pytest.fixture
def anon_client() -> Iterator[TestClient]:
    """No CSRF header, no session. Entering runs the lifespan: migrations + dispatcher."""
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def app_client(anon_client: TestClient) -> TestClient:
    """Password set, logged in, CSRF header on every request."""
    anon_client.headers.update(CSRF)
    assert anon_client.post("/api/setup", json={"password": PASSWORD}).status_code == 204
    assert anon_client.post("/api/login", json={"password": PASSWORD}).status_code == 204
    return anon_client
