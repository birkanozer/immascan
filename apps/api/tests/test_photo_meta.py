from fastapi.testclient import TestClient
from immascan_api.models import Photo, Place, Scan
from sqlalchemy import Engine
from sqlalchemy.orm import Session


def add_photos(client: TestClient, n: int = 1) -> list[str]:
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        scan = Scan(source="import", path="scans/a.tif", width=10, height=10)
        s.add(scan)
        s.flush()
        photos = [Photo(scan_id=scan.id, index=i, rect={}, master_path="m.tif") for i in range(n)]
        s.add_all(photos)
        s.flush()
        return [p.id for p in photos]


def add_place(client: TestClient) -> str:
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        place = Place(name="Bursa", lat=40.18, lon=29.06, source="geonames")
        s.add(place)
        s.flush()
        return place.id


SUMMER = {"kind": "season", "from": "1975-06-01", "to": "1975-08-31", "text": "yaz 1975"}


def test_requires_session(anon_client: TestClient) -> None:
    anon_client.headers["X-ImmaScan"] = "1"
    assert anon_client.patch("/api/photos/x", json={}).status_code == 401
    assert anon_client.patch("/api/photos", json={"ids": ["x"]}).status_code == 401


def test_new_photo_reminds_about_missing_date(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    r = app_client.patch(f"/api/photos/{pid}", json={})
    assert r.status_code == 200
    assert r.json() | {"id": pid} == r.json()
    assert r.json()["date"] == {"kind": "none", "from": None, "to": None, "text": None}
    assert (r.json()["place"], r.json()["description"], r.json()["date_missing"]) == (
        None,
        None,
        True,
    )
    got = app_client.get(f"/api/photos/{pid}").json()  # the reminder flag is in every payload
    assert got["date_missing"] is True and got["date"]["kind"] == "none"
    listed = app_client.get("/api/photos").json()["items"][0]
    assert listed["date_missing"] is True and listed["rotation"] == 0


def test_set_date_place_description_then_clear(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    place = {"name": "Bursa, Türkiye", "lat": 40.18, "lon": 29.06}
    r = app_client.patch(
        f"/api/photos/{pid}", json={"date": SUMMER, "place": place, "description": "Picnic"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["date"] == SUMMER
    assert body["place"] == place | {"place_id": None}
    assert (body["description"], body["date_missing"]) == ("Picnic", False)

    # fields left out stay; each can be cleared on its own
    r = app_client.patch(f"/api/photos/{pid}", json={"place": None})
    assert r.json()["place"] is None
    assert r.json()["date"] == SUMMER
    r = app_client.patch(f"/api/photos/{pid}", json={"date": {"kind": "none"}, "description": ""})
    assert r.json()["date"] == {"kind": "none", "from": None, "to": None, "text": None}
    assert (r.json()["description"], r.json()["date_missing"]) == (None, True)


def test_rejects_bad_input(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    url = f"/api/photos/{pid}"
    bad_date = {"kind": "year", "from": "1975-01-01", "to": "1975-06-30"}
    assert app_client.patch(url, json={"date": bad_date}).json()["detail"] == "invalid_date"
    place = {"name": "x", "lat": 40, "lon": 29, "place_id": "nope"}
    assert app_client.patch(url, json={"place": place}).json()["detail"] == "place_not_found"
    assert (
        app_client.patch(url, json={"place": {"name": "x", "lat": 91, "lon": 0}}).status_code == 422
    )
    assert app_client.patch(url, json={"sepia": True}).status_code == 422  # unknown: not ignored
    assert app_client.patch(url, json={"colour": {"gamma": 2}}).status_code == 422
    assert app_client.patch(url, json={"rotation": 45}).status_code == 422
    assert app_client.patch("/api/photos/missing", json={}).json()["detail"] == "photo_not_found"


def test_rotation_and_metadata_in_one_patch(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    r = app_client.patch(f"/api/photos/{pid}", json={"rotation": 90, "description": "Picnic"})
    assert (r.json()["rotation"], r.json()["description"]) == (90, "Picnic")
    bad = app_client.patch(f"/api/photos/{pid}", json={"rotation": 180, "date": {"kind": "year"}})
    assert bad.json()["detail"] == "invalid_date"  # nothing of it was applied
    assert app_client.get(f"/api/photos/{pid}").json()["rotation"] == 90


def test_favourite_place_id_is_kept(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    fav = add_place(app_client)
    place = {"name": "Bursa", "lat": 40.18, "lon": 29.06, "place_id": fav}
    assert app_client.patch(f"/api/photos/{pid}", json={"place": place}).json()["place"] == place


def test_batch_applies_to_all_and_is_all_or_nothing(app_client: TestClient) -> None:
    a, b = add_photos(app_client, 2)
    r = app_client.patch("/api/photos", json={"ids": [a, b], "date": SUMMER, "description": "x"})
    assert r.status_code == 200
    assert {m["id"] for m in r.json()} == {a, b}
    assert all(m["date"] == SUMMER and m["description"] == "x" for m in r.json())

    r = app_client.patch("/api/photos", json={"ids": [a, "missing"], "description": "changed"})
    assert r.json()["detail"] == "photo_not_found"
    assert app_client.patch(f"/api/photos/{a}", json={}).json()["description"] == "x"
    assert app_client.patch("/api/photos", json={"ids": []}).status_code == 422
