from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from immascan_api.main import create_app


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    (tmp_path / "en").mkdir()
    (tmp_path / "en" / "index.html").write_text("english")
    (tmp_path / "en" / "scan").mkdir()
    (tmp_path / "en" / "scan" / "index.html").write_text("scan")
    (tmp_path / "404.html").write_text("missing")
    monkeypatch.setenv("IMMASCAN_WEB_DIR", str(tmp_path))
    return TestClient(create_app())


def test_locale_pages_resolve_to_index_html(web: TestClient) -> None:
    assert web.get("/en/").text == "english"
    assert web.get("/en/scan/").text == "scan"
    assert web.get("/en/scan", follow_redirects=False).status_code == 307


def test_unknown_path_serves_404_page(web: TestClient) -> None:
    r = web.get("/de/")
    assert (r.status_code, r.text) == (404, "missing")


def test_api_is_untouched(web: TestClient) -> None:
    assert web.get("/api/health").json()["status"] == "ok"
    r = web.get("/api/nope")
    assert r.status_code == 404
    assert r.headers["content-type"] == "application/problem+json"
    r = web.post("/api/nope", headers={"X-ImmaScan": "1"})  # unknown API route: 404 for any method
    assert r.status_code == 404
    assert r.headers["content-type"] == "application/problem+json"


def test_no_web_dir_means_no_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMASCAN_WEB_DIR", str(tmp_path / "absent"))
    assert TestClient(create_app()).get("/").status_code == 404
