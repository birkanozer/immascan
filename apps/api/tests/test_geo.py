import http.server
import json
import shutil
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import immascan_api.db
import pytest
from fastapi.testclient import TestClient
from immascan_api import geo, jobs, outbound
from immascan_api.jobs import JobCancelled
from immascan_api.main import create_app
from immascan_api.models import Job, Photo, Scan, Setting
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session
from test_jobs import add_job, wait_for
from test_schema import from_revision


def row(
    gid: int,
    name: str,
    ascii_: str,
    alt: str,
    cls: str,
    cc: str,
    adm: str,
    pop: int,
    lat: float = 40.18,
    lon: float = 29.06,
) -> str:
    cols = [
        str(gid),
        name,
        ascii_,
        alt,
        str(lat),
        str(lon),
        cls,
        "PPL",
        cc,
        "",
        adm,
        "",
        "",
        "",
    ]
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
    assert anon_client.get("/api/places/nearest?lat=40&lon=29").status_code == 401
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
    reverse_body: ClassVar[dict[str, object]] = {
        "display_name": "Kadıköy, İstanbul, Türkiye",
        "lat": "40.99",
        "lon": "29.03",
        "address": {"country_code": "tr"},
    }

    def do_GET(self) -> None:
        Nominatim.seen.append((self.path, self.headers["User-Agent"]))
        Nominatim.times.append(time.monotonic())
        if self.path.startswith("/reverse"):
            body = json.dumps(Nominatim.reverse_body).encode()
        else:
            body = json.dumps(
                [{"display_name": "Bursa, Türkiye", "lat": "40.18", "lon": "29.06",
                  "osm_type": "node", "osm_id": 7}]
            ).encode()  # fmt: skip
        if "redirect" in self.path or (
            self.path.startswith("/reverse") and "lat=12.34" in self.path
        ):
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
    Nominatim.reverse_body = {
        "display_name": "Kadıköy, İstanbul, Türkiye",
        "lat": "40.99",
        "lon": "29.03",
        "address": {"country_code": "tr"},
    }
    server = http.server.HTTPServer(("127.0.0.1", 0), Nominatim)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    geo._nom_cache.clear()
    if hasattr(geo, "_nom_rev_cache"):
        geo._nom_rev_cache.clear()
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


def test_nearest_local_within_radius(dump: Path, app_client: TestClient) -> None:
    near_rows = [
        # ~3 km north of (40.18, 29.06)
        row(10, "Mudanya", "Mudanya", "", "P", "TR", "16", 100_000, lat=40.207, lon=29.06),
        # ~40 km north of (40.18, 29.06)
        row(11, "Yalova", "Yalova", "", "P", "TR", "16", 120_000, lat=40.54, lon=29.06),
    ]
    with zipfile.ZipFile(dump / "TR.zip", "w") as z:
        z.writestr("TR.txt", "\n".join(near_rows) + "\n")
    install(app_client)

    r = app_client.get("/api/places/nearest", params={"lat": 40.18, "lon": 29.06})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "local"
    assert body["offer_pack"] is None
    assert body["item"]["name"] == "Mudanya, Bursa, Turkey"
    assert body["item"]["source"] == "geonames"

    # outside the 25 km radius: neither place matches
    far = app_client.get("/api/places/nearest", params={"lat": 41.0, "lon": 29.0})
    assert far.status_code == 200
    assert far.json() == {"item": None, "source": None, "offer_pack": None}

    # deleting the pack removes its coordinates from nearest too
    assert app_client.delete("/api/geo/packs/TR").status_code == 204
    gone = app_client.get("/api/places/nearest", params={"lat": 40.18, "lon": 29.06})
    assert gone.json() == {"item": None, "source": None, "offer_pack": None}


def test_nearest_prefers_populated_place_over_closer_feature_and_falls_back(
    dump: Path, app_client: TestClient
) -> None:
    # Case 1: unpopulated terrain/water feature at ~1 km vs populated villages at ~3 km and ~6 km.
    # Within the radius, the closest row with population > 0 wins over closer population=0 rows.
    rows = [
        row(
            101, "Değirmen Deresi", "Degirmen Deresi", "", "H", "TR", "16", 0, lat=40.189, lon=29.06
        ),
        row(102, "Küçük Köy", "Kucuk Koy", "", "P", "TR", "16", 400, lat=40.207, lon=29.06),
        row(103, "Büyük Şehir", "Buyuk Sehir", "", "P", "TR", "16", 500_000, lat=40.234, lon=29.06),
        # Case 2 region (~100 km away): only population=0 features within 25 km, plus a city outside
        row(201, "Gölcük", "Golcuk", "", "H", "TR", "16", 0, lat=41.009, lon=30.0),
        row(202, "Büyük Tepe", "Buyuk Tepe", "", "T", "TR", "16", 0, lat=41.036, lon=30.0),
        row(203, "Uzak Şehir", "Uzak Sehir", "", "P", "TR", "16", 200_000, lat=41.36, lon=30.0),
    ]
    with zipfile.ZipFile(dump / "TR.zip", "w") as z:
        z.writestr("TR.txt", "\n".join(rows) + "\n")
    install(app_client)

    # Case 1: closest populated place (~3 km) beats closer creek (~1 km) and farther city (~6 km)
    r1 = app_client.get("/api/places/nearest", params={"lat": 40.18, "lon": 29.06})
    assert r1.status_code == 200
    assert r1.json()["source"] == "local"
    assert r1.json()["item"]["name"] == "Küçük Köy, Bursa, Turkey"

    # Case 2: when no populated row exists within 25 km, falls back to the closest row of any kind
    r2 = app_client.get("/api/places/nearest", params={"lat": 41.0, "lon": 30.0})
    assert r2.status_code == 200
    assert r2.json()["source"] == "local"
    assert r2.json()["item"]["name"] == "Gölcük, Bursa, Turkey"


def test_nearest_prefers_a_hamlet_without_population_over_a_populated_area(
    dump: Path, app_client: TestClient
) -> None:
    """Class P counts as a place even with population 0; a populated row of another class (an
    administrative area) does not, and a populated town farther away loses to the hamlet."""
    rows = [
        row(301, "Merkez İlçe", "Merkez Ilce", "", "A", "TR", "16", 90_000, lat=40.185, lon=29.06),
        row(302, "Küçük Mezra", "Kucuk Mezra", "", "P", "TR", "16", 0, lat=40.198, lon=29.06),
        row(303, "Kasaba", "Kasaba", "", "P", "TR", "16", 5_000, lat=40.234, lon=29.06),
    ]
    with zipfile.ZipFile(dump / "TR.zip", "w") as z:
        z.writestr("TR.txt", "\n".join(rows) + "\n")
    install(app_client)
    r = app_client.get("/api/places/nearest", params={"lat": 40.18, "lon": 29.06})
    assert r.json()["item"]["name"] == "Küçük Mezra, Bursa, Turkey"


def test_nearest_no_pack_offline_makes_no_network_call(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_kw: object) -> object:
        raise AssertionError("outbound.stream must not be called")

    monkeypatch.setattr(outbound, "stream", boom)

    r = app_client.get("/api/places/nearest", params={"lat": 40.99, "lon": 29.03, "online": False})
    assert r.status_code == 200
    assert r.json() == {"item": None, "source": None, "offer_pack": None}

    # online=true still makes no outbound request while Nominatim is disabled in settings
    r2 = app_client.get("/api/places/nearest", params={"lat": 40.99, "lon": 29.03, "online": True})
    assert r2.status_code == 200
    assert r2.json() == {"item": None, "source": None, "offer_pack": None}


def test_nearest_nominatim_reverse_and_offer_pack(
    dump: Path, app_client: TestClient, nominatim: str
) -> None:
    app_client.put("/api/geo/config", json={"nominatim_url": nominatim, "nominatim_enabled": True})

    # online=false still skips Nominatim even when enabled in settings
    r_off = app_client.get("/api/places/nearest", params={"lat": 40.99, "lon": 29.03})
    assert r_off.status_code == 200
    assert r_off.json() == {"item": None, "source": None, "offer_pack": None}
    assert Nominatim.seen == []

    r = app_client.get("/api/places/nearest", params={"lat": 40.99, "lon": 29.03, "online": True})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "nominatim"
    assert body["offer_pack"] == "TR"
    assert body["item"]["name"] == "Kadıköy, İstanbul, Türkiye"
    assert body["item"]["source"] == "nominatim"
    assert len(Nominatim.seen) == 1
    assert Nominatim.seen[0][0].startswith("/reverse?")
    assert "format=jsonv2" in Nominatim.seen[0][0]
    assert "zoom=14" in Nominatim.seen[0][0]
    assert Nominatim.seen[0][1].startswith("ImmaScan/")

    # cached: second call at the same point does not hit Nominatim again
    r_cached = app_client.get(
        "/api/places/nearest", params={"lat": 40.99, "lon": 29.03, "online": True}
    )
    assert r_cached.json() == body
    assert len(Nominatim.seen) == 1

    # when TR is already installed (no row near 40.99, 29.03), offer_pack is None
    install(app_client)
    r_inst = app_client.get(
        "/api/places/nearest", params={"lat": 40.99, "lon": 29.03, "online": True}
    )
    assert r_inst.json()["source"] == "nominatim"
    assert r_inst.json()["offer_pack"] is None


def test_nearest_out_of_range(app_client: TestClient) -> None:
    assert (
        app_client.get("/api/places/nearest", params={"lat": 95.0, "lon": 0.0}).status_code == 422
    )
    assert (
        app_client.get("/api/places/nearest", params={"lat": -91.0, "lon": 0.0}).status_code == 422
    )
    assert (
        app_client.get("/api/places/nearest", params={"lat": 0.0, "lon": 181.0}).status_code == 422
    )


def test_geo_coords_stays_in_step_with_pack_lifecycle(dump: Path, app_client: TestClient) -> None:
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    install(app_client)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 5

    # re-import with a smaller pack replaces geo_coords too
    with zipfile.ZipFile(dump / "TR.zip", "w") as z:
        z.writestr(
            "TR.txt",
            row(20, "İznik", "Iznik", "", "P", "TR", "16", 45_000, lat=40.43, lon=29.72) + "\n",
        )
    install(app_client)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 1
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names").scalar() == 1
    assert (
        app_client.get("/api/places/nearest", params={"lat": 40.43, "lon": 29.72}).json()["item"][
            "name"
        ]
        == "İznik, Bursa, Turkey"
    )
    # old coordinates are gone
    assert (
        app_client.get("/api/places/nearest", params={"lat": 40.18, "lon": 29.06}).json()["item"]
        is None
    )

    # failed re-import keeps the installed geo_coords intact with no partial rows
    (dump / "TR.zip").write_bytes(b"corrupt")
    r = app_client.post("/api/geo/packs/TR")
    wait_for(app_client, r.json()["id"], "failed")
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 1
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names").scalar() == 1
    assert (
        app_client.get("/api/places/nearest", params={"lat": 40.43, "lon": 29.72}).json()["item"][
            "name"
        ]
        == "İznik, Bursa, Turkey"
    )

    # delete removes both geo_names and geo_coords
    assert app_client.delete("/api/geo/packs/TR").status_code == 204
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 0

    # re-install after delete (reused FTS5 rowids) and mid-batch failure keeps coords intact
    rows_3 = [
        row(30, "İznik", "Iznik", "", "P", "TR", "16", 45_000, lat=40.43, lon=29.72),
        row(31, "Gemlik", "Gemlik", "", "P", "TR", "16", 110_000, lat=40.43, lon=29.16),
        row(32, "Orhangazi", "Orhangazi", "", "P", "TR", "16", 80_000, lat=40.49, lon=29.31),
    ]
    with zipfile.ZipFile(dump / "TR.zip", "w") as z:
        z.writestr("TR.txt", "\n".join(rows_3) + "\n")
    install(app_client)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords WHERE pack = 'TR'").scalar() == 3
    # a full first batch commits to staging, then a corrupt row (bad float lat) fails batch 2;
    # the import runs in a worker process, so BATCH cannot be patched smaller here
    bad_rows = [
        row(1000 + i, f"Köy {i}", f"Koy {i}", "", "P", "TR", "16", 100, lat=40.0, lon=29.0)
        for i in range(geo.BATCH)
    ] + [
        "42\tBroken\tBroken\t\tnot-a-float\t29.0\tP\tPPL\tTR\t\t16\t\t\t\t\t0\t\t\tEurope/Istanbul\t2020-01-01",
    ]
    with zipfile.ZipFile(dump / "TR.zip", "w") as z:
        z.writestr("TR.txt", "\n".join(bad_rows) + "\n")
    r_bad = app_client.post("/api/geo/packs/TR")
    wait_for(app_client, r_bad.json()["id"], "failed")
    with engine.connect() as c:
        # old 3 rows remain intact, zero staging rows leaked
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 3
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords WHERE pack = 'TR'").scalar() == 3
    hit = app_client.get("/api/places/nearest", params={"lat": 40.43, "lon": 29.72}).json()
    assert hit["item"]["name"] == "İznik, Bursa, Turkey"


def test_nearest_after_0009_migration_from_0008(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations",
        tmp_path / "migrations",
        ignore=from_revision("0009"),
    )
    engine = immascan_api.db.make_engine(data / "immascan.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    immascan_api.db.migrate(engine)  # up to 0008
    with engine.begin() as c:
        c.execute(text("INSERT INTO geo_packs(id, downloaded_at, rows) VALUES ('TR', 'now', 1)"))
        c.execute(
            text(
                "INSERT INTO geo_names(name, ascii, alt_names, admin1, country, lat, lon, "
                "population, geonameid, pack) VALUES ('Bursa', 'Bursa', '', 'Bursa', 'Turkey', "
                "40.18, 29.06, 1900000, 750269, 'TR')"
            )
        )
    engine.dispose()
    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    monkeypatch.setenv("IMMASCAN_DATA", str(data))
    monkeypatch.setenv("IMMASCAN_WORKERS", "1")
    with TestClient(create_app()) as client:
        client.headers["X-ImmaScan"] = "1"
        assert client.post("/api/setup", json={"password": "correct horse"}).status_code == 204
        assert client.post("/api/login", json={"password": "correct horse"}).status_code == 204
        r = client.get("/api/places/nearest", params={"lat": 40.185, "lon": 29.06})
        assert r.status_code == 200
        body = r.json()
        assert body["source"] == "local"
        assert body["item"]["name"] == "Bursa, Turkey"


def test_nearest_nominatim_refuses_redirect_throttles_and_caps_name(
    app_client: TestClient, nominatim: str
) -> None:
    app_client.put("/api/geo/config", json={"nominatim_url": nominatim, "nominatim_enabled": True})

    # 302 redirect is refused, not followed
    r_redir = app_client.get(
        "/api/places/nearest", params={"lat": 12.34, "lon": 56.78, "online": True}
    )
    assert r_redir.status_code == 200
    assert r_redir.json() == {"item": None, "source": None, "offer_pack": None}
    assert len(Nominatim.seen) == 1

    # display_name > 200 chars is capped to 200 chars AND second request respects 1 req/s lock
    Nominatim.reverse_body = {
        "display_name": "A" * 260,
        "lat": "41.01",
        "lon": "28.97",
        "address": {"country_code": "tr"},
    }
    r_long = app_client.get(
        "/api/places/nearest", params={"lat": 41.01, "lon": 28.97, "online": True}
    )
    assert r_long.status_code == 200
    assert len(r_long.json()["item"]["name"]) == 200
    assert len(Nominatim.seen) == 2
    assert Nominatim.times[1] - Nominatim.times[0] >= 0.5


def test_pack_import_reports_progress_and_cancel_leaves_nothing(
    dump: Path, app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    monkeypatch.setattr(geo, "BATCH", 2)
    monkeypatch.setattr(jobs, "REPORT_SECONDS", 0.0)

    # 1. First install cancelled mid-batch: progress was reported, zero partial rows or files left
    job_id = add_job(
        app_client, kind="geo_pack", payload={"pack": "TR"}, status="running", owner="api:1"
    )
    real_report = jobs.report
    seen: list[float] = []

    def cancel_on_batch(payload: dict[str, object], fraction: float) -> bool:
        seen.append(fraction)
        if fraction > 0.5:
            assert app_client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
        return real_report(payload, fraction)

    monkeypatch.setattr(jobs, "report", cancel_on_batch)
    with pytest.raises(JobCancelled):
        geo.import_pack({"pack": "TR", "_job": [job_id, "api:1"]})
    assert any(0.0 < f <= 0.5 for f in seen) and any(f > 0.5 for f in seen)
    assert app_client.get("/api/geo/packs").json()["installed"] == []
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names").scalar() == 0
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 0
    assert not (data_dir / "geo" / "TR.zip").exists()
    assert not list((data_dir / "geo").glob("*.part"))

    # 2. Re-import cancelled mid-batch keeps the existing installed pack intact
    monkeypatch.setattr(jobs, "report", real_report)
    install(app_client)
    re_id = add_job(
        app_client, kind="geo_pack", payload={"pack": "TR"}, status="running", owner="api:2"
    )

    def cancel_reimport(payload: dict[str, object], fraction: float) -> bool:
        if fraction > 0.5:
            assert app_client.post(f"/api/jobs/{re_id}/cancel").status_code == 200
        return real_report(payload, fraction)

    monkeypatch.setattr(jobs, "report", cancel_reimport)
    with pytest.raises(JobCancelled):
        geo.import_pack({"pack": "TR", "_job": [re_id, "api:2"]})
    assert app_client.get("/api/geo/packs").json()["installed"][0]["rows"] == 5
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names").scalar() == 5
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 5
    assert (data_dir / "geo" / "TR.zip").exists()
    assert not list((data_dir / "geo").glob("*.part"))

    # 3. Cancel while throttled (caught at final owns() check): leaves nothing behind
    monkeypatch.setattr(jobs, "report", real_report)
    assert app_client.delete("/api/geo/packs/TR").status_code == 204
    monkeypatch.setattr(jobs, "REPORT_SECONDS", 60.0)
    late_id = add_job(
        app_client, kind="geo_pack", payload={"pack": "TR"}, status="running", owner="api:3"
    )
    cancelled = False

    def cancel_after_first(payload: dict[str, object], fraction: float) -> bool:
        nonlocal cancelled
        ok = real_report(payload, fraction)
        if not cancelled:
            cancelled = True
            assert app_client.post(f"/api/jobs/{late_id}/cancel").status_code == 200
        return ok

    monkeypatch.setattr(jobs, "report", cancel_after_first)
    with pytest.raises(JobCancelled):
        geo.import_pack({"pack": "TR", "_job": [late_id, "api:3"]})
    assert app_client.get("/api/geo/packs").json()["installed"] == []
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names").scalar() == 0
        assert c.exec_driver_sql("SELECT count(*) FROM geo_coords").scalar() == 0
    assert not (data_dir / "geo" / "TR.zip").exists()
    assert not list((data_dir / "geo").glob("*.part"))


def test_cancel_after_pack_commit_returns_409_and_keeps_job_done(
    dump: Path, app_client: TestClient, data_dir: Path
) -> None:
    job_id = add_job(
        app_client, kind="geo_pack", payload={"pack": "TR"}, status="running", owner="api:1"
    )
    geo.import_pack({"pack": "TR", "_job": [job_id, "api:1"]})
    r = app_client.post(f"/api/jobs/{job_id}/cancel")
    assert (r.status_code, r.json()["detail"]) == (409, "job_already_finished")
    body = app_client.get(f"/api/jobs/{job_id}").json()
    assert (body["status"], body["progress"], body["error"]) == ("done", 1.0, None)
    assert [p["id"] for p in app_client.get("/api/geo/packs").json()["installed"]] == ["TR"]
    assert (data_dir / "geo" / "TR.zip").exists()


def test_reimport_swaps_rows_by_pack(
    dump: Path, app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another pack deleted mid-import must not disturb the swap; staging rows never outlive it.
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    install(app_client)
    with engine.begin() as c:
        c.exec_driver_sql(
            "INSERT INTO geo_names(name, ascii, alt_names, admin1, country, lat, lon, population,"
            " geonameid, pack) VALUES ('X', 'X', '', '', 'XX', 0, 0, 0, 1, 'XX')"
        )
    monkeypatch.setattr(geo, "BATCH", 2)
    monkeypatch.setattr(jobs, "REPORT_SECONDS", 0.0)
    real_report = jobs.report

    def drop_other(payload: dict[str, object], fraction: float) -> bool:
        with engine.begin() as c:
            c.exec_driver_sql("DELETE FROM geo_names WHERE pack = 'XX'")
        return real_report(payload, fraction)

    monkeypatch.setattr(jobs, "report", drop_other)
    job_id = add_job(
        app_client, kind="geo_pack", payload={"pack": "TR"}, status="running", owner="api:1"
    )
    geo.import_pack({"pack": "TR", "_job": [job_id, "api:1"]})
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names WHERE pack = 'TR'").scalar() == 5
        assert c.exec_driver_sql("SELECT count(*) FROM geo_names WHERE pack = '~TR'").scalar() == 0
    assert names(app_client, "bursa")[0] == "Bursa, Turkey"
