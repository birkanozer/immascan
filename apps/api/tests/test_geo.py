import http.server
import json
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient
from immascan_api import geo, outbound
from immascan_api.models import Job, Photo, Scan, Setting
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_jobs import wait_for


def row(gid: int, name: str, ascii_: str, alt: str, cls: str, cc: str, adm: str, pop: int) -> str:
    cols = [str(gid), name, ascii_, alt, "40.18", "29.06", cls, "PPL", cc, "", adm, "", "", "", ""]
    cols += [str(pop), "", "", "Europe/Istanbul", "2020-01-01"]
    return "\t".join(cols)


TR_ROWS = [
    row(1, "Bursa", "Bursa", "Brusa,Prusa", "P", "TR", "16", 1_900_000),
    row(2, "Bursa Merkez", "Bursa Merkez", "", "P", "TR", "16", 5_000),
    row(3, "Uludağ", "Uludag", "Olympus", "T", "TR", "16", 0),
    row(4, "Şanlıurfa", "Sanliurfa", "Urfa", "P", "TR", "63", 600_000),
    row(5, "Bursa Creek", "Bursa Creek", "", "S", "TR", "16", 0),  # skipped: S
    row(6, "Burdur", "Burdur", "", "P", "TR", "15", 100_000),
]


@pytest.fixture
def dump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake GeoNames download server as a directory behind a file:// URL. Tests list this
    fixture before `app_client`: job workers take the environment from when the app started."""
    d = tmp_path / "dump"
    d.mkdir()
    with zipfile.ZipFile(d / "TR.zip", "w") as z:
        z.writestr("TR.txt", "\n".join(TR_ROWS) + "\n")
        z.writestr("readme.txt", "x")
    (d / "admin1CodesASCII.txt").write_text(
        "TR.16\tBursa\tBursa\t750269\nTR.63\tSanliurfa\tSanliurfa\t1\n"
    )
    (d / "countryInfo.txt").write_text(
        "#ISO\tISO3\tISO-Numeric\tfips\tCountry\nTR\tTUR\t792\tTU\tTurkey\tAnkara\n"
    )
    monkeypatch.setenv("IMMASCAN_GEONAMES_URL", d.as_uri())
    return d


def install(client: TestClient) -> None:
    r = client.post("/api/geo/packs/TR")
    assert r.status_code == 202
    wait_for(client, r.json()["id"], "done")


def names(client: TestClient, q: str, online: bool = False) -> list[str]:
    r = client.get("/api/geocode", params={"q": q, "online": online})
    assert r.status_code == 200
    return [c["name"] for c in r.json()["items"]]


def test_requires_session(anon_client: TestClient) -> None:
    anon_client.headers["X-ImmaScan"] = "1"
    assert anon_client.get("/api/geocode?q=x").status_code == 401
    assert anon_client.post("/api/geo/packs/TR").status_code == 401


def test_pack_lifecycle(dump: Path, app_client: TestClient, data_dir: Path) -> None:
    packs = app_client.get("/api/geo/packs").json()
    assert "TR" in packs["available"] and "cities500" in packs["available"]
    assert packs["installed"] == []
    install(app_client)
    [tr] = app_client.get("/api/geo/packs").json()["installed"]
    assert (tr["id"], tr["rows"]) == ("TR", 5)  # the building (class S) is filtered out
    assert (data_dir / "geo" / "TR.zip").exists()

    install(app_client)  # re-import replaces, never duplicates
    assert app_client.get("/api/geo/packs").json()["installed"][0]["rows"] == 5
    assert names(app_client, "bursa").count("Bursa, Turkey") == 1

    assert app_client.delete("/api/geo/packs/TR").status_code == 204
    assert app_client.get("/api/geo/packs").json()["installed"] == []
    assert names(app_client, "bursa") == []
    assert not (data_dir / "geo" / "TR.zip").exists()
    assert app_client.delete("/api/geo/packs/TR").json()["detail"] == "pack_not_found"


def test_unknown_pack_and_busy(dump: Path, app_client: TestClient) -> None:
    assert app_client.post("/api/geo/packs/ZZ").json()["detail"] == "pack_not_found"
    assert app_client.post("/api/geo/packs/..%2Fetc").status_code == 404
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.add(Job(kind="geo_pack", payload={"pack": "TR"}, status="running"))
    assert app_client.post("/api/geo/packs/TR").json()["detail"] == "pack_busy"


def test_failed_reimport_keeps_the_installed_pack(dump: Path, app_client: TestClient) -> None:
    install(app_client)
    (dump / "TR.zip").write_bytes(b"not a zip")
    r = app_client.post("/api/geo/packs/TR")
    wait_for(app_client, r.json()["id"], "failed")
    [tr] = app_client.get("/api/geo/packs").json()["installed"]
    assert tr["rows"] == 5
    assert names(app_client, "bursa")[0] == "Bursa, Turkey"
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with engine.connect() as c:  # the failed run left no partial rows behind
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names").scalar() == 5


def test_failed_first_install_leaves_nothing(dump: Path, app_client: TestClient) -> None:
    (dump / "TR.zip").write_bytes(b"not a zip")
    r = app_client.post("/api/geo/packs/TR")
    wait_for(app_client, r.json()["id"], "failed")
    assert app_client.get("/api/geo/packs").json()["installed"] == []
    assert names(app_client, "bursa") == []


def test_reimport_replaces_the_old_rows(dump: Path, app_client: TestClient) -> None:
    install(app_client)
    with zipfile.ZipFile(dump / "TR.zip", "w") as z:
        z.writestr("TR.txt", TR_ROWS[0] + "\n")
    install(app_client)
    [tr] = app_client.get("/api/geo/packs").json()["installed"]
    assert tr["rows"] == 1
    assert names(app_client, "burdur") == []


def test_search_ranking_and_display(dump: Path, app_client: TestClient) -> None:
    install(app_client)
    assert names(app_client, "bursa")[:2] == ["Bursa, Turkey", "Bursa Merkez, Bursa, Turkey"]
    assert names(app_client, "bur")[0] == "Bursa, Turkey"  # prefix, then population
    assert names(app_client, "olympus") == ["Uludağ, Bursa, Turkey"]  # alternate names
    assert names(app_client, "Sanliurfa")[0].startswith("Şanlıurfa")
    assert names(app_client, "ŞANLIURFA")[0].startswith("Şanlıurfa")
    assert names(app_client, "bursa turkey")[0] == "Bursa, Turkey"
    assert names(app_client, '"; DROP TABLE') == []  # query syntax is neutralised


def test_favourites_are_candidates_and_crud(dump: Path, app_client: TestClient) -> None:
    r = app_client.post("/api/places", json={"name": "Grandma's house", "lat": 40.1, "lon": 29.0})
    assert r.status_code == 201
    fav = r.json()
    assert fav["source"] == "map"
    hit = app_client.get("/api/geocode", params={"q": "grandma"}).json()["items"][0]
    assert (hit["source"], hit["place_id"]) == ("favourite", fav["id"])

    r = app_client.patch(f"/api/places/{fav['id']}", json={"name": "Nene"})
    assert r.json()["name"] == "Nene"
    assert app_client.get("/api/places").json() == {"items": [r.json()], "next_cursor": None}
    bad = app_client.post("/api/places", json={"name": "x", "lat": 100, "lon": 0})
    assert bad.status_code == 422

    assert app_client.delete(f"/api/places/{fav['id']}").status_code == 204
    assert app_client.delete(f"/api/places/{fav['id']}").json()["detail"] == "place_not_found"


def test_deleting_a_favourite_keeps_the_photos_place(app_client: TestClient) -> None:
    fav = app_client.post("/api/places", json={"name": "Home", "lat": 1, "lon": 2}).json()["id"]
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        scan = Scan(source="import", path="a", width=1, height=1)
        s.add(scan)
        s.flush()
        photo = Photo(scan_id=scan.id, index=0, rect={}, master_path="m", place_id=fav)
        photo.place_name, photo.lat, photo.lon = "Home", 1.0, 2.0
        s.add(photo)
        s.flush()
        pid = photo.id
    app_client.delete(f"/api/places/{fav}")
    with Session(engine) as s:
        p = s.get(Photo, pid)
        assert p is not None
        assert (p.place_id, p.place_name, p.lat) == (None, "Home", 1.0)


class Nominatim(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, str]]] = []
    times: ClassVar[list[float]] = []  # when each request arrived

    def do_GET(self) -> None:
        Nominatim.seen.append((self.path, self.headers["User-Agent"]))
        Nominatim.times.append(time.monotonic())
        body = json.dumps(
            [{"display_name": "Bursa, Türkiye", "lat": "40.18", "lon": "29.06", "osm_type": "node",
              "osm_id": 7}]
        ).encode()  # fmt: skip
        if "redirect" in self.path:
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest")  # leak-scan: allow
            self.end_headers()
            return
        self.send_response(200 if "fail" not in self.path else 500)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def nominatim(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setattr(outbound, "_blocked", lambda ip: False)  # a local server, for this test
    Nominatim.seen, Nominatim.times = [], []
    server = http.server.HTTPServer(("127.0.0.1", 0), Nominatim)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    geo._nom_cache.clear()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_nominatim_is_off_by_default_then_cached_throttled_and_identified(
    app_client: TestClient, nominatim: str
) -> None:
    assert app_client.get("/api/geo/config").json() == {
        "nominatim_url": geo.NOMINATIM_DEFAULT,  # prefilled, editable
        "nominatim_enabled": False,  # local-first: online search is opt-in
    }
    assert names(app_client, "bursa", online=True) == []
    assert Nominatim.seen == []

    assert (
        app_client.put(
            "/api/geo/config", json={"nominatim_url": nominatim, "nominatim_enabled": True}
        ).status_code
        == 200
    )
    assert app_client.put("/api/geo/config", json={"nominatim_url": "ftp://x"}).status_code == 422
    assert names(app_client, "bursa") == []  # as-you-type searches never reach Nominatim
    assert Nominatim.seen == []
    assert names(app_client, "bursa", online=True) == ["Bursa, Türkiye"]
    assert names(app_client, "BURSA ", online=True) == ["Bursa, Türkiye"]  # cached
    assert len(Nominatim.seen) == 1
    assert Nominatim.seen[0][1].startswith("ImmaScan/")

    names(app_client, "izmir", online=True)
    assert len(Nominatim.seen) == 2
    assert (
        Nominatim.times[1] - Nominatim.times[0] >= 0.5
    )  # throttled to ~1 request per second (arrival jitter on a loaded host)


def test_a_url_without_the_switch_is_not_used_and_an_old_install_counts_as_enabled(
    app_client: TestClient, nominatim: str
) -> None:
    app_client.put("/api/geo/config", json={"nominatim_url": nominatim})  # switch left off
    assert names(app_client, "bursa", online=True) == []
    assert Nominatim.seen == []
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():  # saved before the switch existed: only a URL
        s.merge(Setting(key="geocoder", value={"nominatim_url": nominatim}))
    assert app_client.get("/api/geo/config").json()["nominatim_enabled"] is True
    assert names(app_client, "bursa", online=True) == ["Bursa, Türkiye"]


def test_nominatim_failure_is_reported_not_raised(app_client: TestClient, nominatim: str) -> None:
    app_client.put("/api/geo/config", json={"nominatim_url": nominatim, "nominatim_enabled": True})
    r = app_client.get("/api/geocode", params={"q": "fail", "online": True}).json()
    assert r == {"items": [], "failed": ["nominatim"]}
    app_client.put("/api/geo/config", json={"nominatim_url": None, "nominatim_enabled": False})
    assert (
        app_client.get("/api/geocode", params={"q": "fail", "online": True}).json()["failed"] == []
    )


def test_nominatim_redirects_are_not_followed(app_client: TestClient, nominatim: str) -> None:
    app_client.put("/api/geo/config", json={"nominatim_url": nominatim, "nominatim_enabled": True})
    r = app_client.get("/api/geocode", params={"q": "redirect", "online": True}).json()
    assert r == {"items": [], "failed": ["nominatim"]}
    assert len(Nominatim.seen) == 1  # the redirect target was not requested


def test_nominatim_url_must_not_be_loopback_or_metadata(app_client: TestClient) -> None:
    for bad in (
        "http://127.0.0.1:8080",
        "http://169.254.169.254/",
        "http://[::1]/",
    ):  # leak-scan: allow
        r = app_client.put("/api/geo/config", json={"nominatim_url": bad})
        assert (r.status_code, r.json()["detail"]) == (422, "invalid_config")
    assert app_client.get("/api/geo/config").json()["nominatim_url"] == geo.NOMINATIM_DEFAULT


def test_nominatim_url_stored_before_the_check_is_refused_on_use(
    app_client: TestClient, nominatim: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_client.put("/api/geo/config", json={"nominatim_url": nominatim, "nominatim_enabled": True})
    monkeypatch.undo()  # the guard is back: the stored loopback URL fails at request time
    r = app_client.get("/api/geocode", params={"q": "late", "online": True}).json()
    assert r == {"items": [], "failed": ["nominatim"]}
    assert Nominatim.seen == []


def test_fold_turkish_i() -> None:
    assert geo.fold("İZMİR Işık") == "izmir isik"
