"""Albums (m14): presets, bulk date and place, moves, the built-in Default album."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from immascan_api import imports, jobs, split
from immascan_api.models import Album, Export, ExportTarget, Job, Photo, Scan, Scanner, ScannerPath
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_imports import image, upload
from test_photo_meta import SUMMER, add_photos
from test_split import THREE, add_scan

YEAR = {"kind": "year", "from": "1980-01-01", "to": "1980-12-31", "text": "1980"}
BURSA = {"name": "Bursa", "lat": 40.18, "lon": 29.06, "place_id": None}
IZMIR = {"name": "Izmir", "lat": 38.42, "lon": 27.14, "place_id": None}


def engine_of(client: TestClient) -> Engine:
    return client.app.state.engine  # type: ignore[attr-defined, no-any-return]


def album(client: TestClient, **body: Any) -> dict[str, Any]:
    r = client.post("/api/albums", json={"name": "Summer", **body})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def photo(client: TestClient, pid: str) -> dict[str, Any]:
    return client.get(f"/api/photos/{pid}").json()  # type: ignore[no-any-return]


def set_status(client: TestClient, pid: str, status: str) -> None:
    with Session(engine_of(client)) as s, s.begin():
        s.get_one(Photo, pid).status = status


def test_default_album_is_listed_first_and_cannot_change(app_client: TestClient) -> None:
    add_photos(app_client, 2)
    album(app_client, name="Wedding")
    got = app_client.get("/api/albums").json()
    assert [(a["id"], a["name"], a["builtin"], a["photos"]) for a in got] == [
        ("default", None, True, 2),
        (got[1]["id"], "Wedding", False, 0),
    ]
    assert got[0]["presets"] == {
        "scanner_id": None, "dpi": None, "mode": None, "auto_colour": None, "colour_preset": None,
        "keep_tone": None, "auto_split": None, "disc_colour": None, "export_format": None,
    }  # fmt: skip
    assert app_client.patch("/api/albums/default", json={"name": "x"}).status_code == 409
    assert app_client.delete("/api/albums/default").json()["detail"] == "album_builtin"
    assert app_client.patch("/api/albums/nope", json={"name": "x"}).status_code == 404


def test_presets_are_checked_by_shape_and_scanner(app_client: TestClient) -> None:
    bad = [{"dpi": 10}, {"mode": "sepia"}, {"colour": True}, {"scanner_id": "gone"},
           {"export_format": "gif"}]  # fmt: skip
    for presets in bad:
        r = app_client.post("/api/albums", json={"name": "A", "presets": presets})
        assert r.status_code == 422, presets
    assert app_client.post("/api/albums", json={"name": " "}).status_code == 422
    assert app_client.post("/api/albums", json={"name": "A", "description": "x"}).status_code == 422
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(Scanner(id="sc", name="Flatbed"))
        s.add(ScannerPath(scanner_id="sc", kind="escl_manual", url="https://x/eSCL"))
    presets = {"scanner_id": "sc", "dpi": 600, "mode": "gray", "auto_colour": True,
               "colour_preset": "sepia", "keep_tone": "always", "disc_colour": True,
               "export_format": "png"}  # fmt: skip
    a = album(app_client, presets={**presets, "auto_split": False})
    assert a["presets"] == {**presets, "auto_split": False}
    r = app_client.patch(f"/api/albums/{a['id']}", json={"name": "Renamed", "presets": {}})
    assert (r.json()["name"], r.json()["presets"]["dpi"]) == ("Renamed", None)
    app_client.delete("/api/scanners/sc")  # a removed scanner leaves a stale preset: ignored
    assert app_client.get("/api/albums").json()[1]["presets"]["scanner_id"] is None


def test_album_values_fill_only_empty_fields_and_follow_the_album(
    app_client: TestClient,
) -> None:
    own_date, own_place, empty = add_photos(app_client, 3)
    a = album(app_client)
    app_client.post(f"/api/albums/{a['id']}/photos", json={"ids": [own_date, own_place, empty]})
    app_client.patch(f"/api/photos/{own_date}", json={"date": SUMMER})
    app_client.patch(f"/api/photos/{own_place}", json={"place": IZMIR})
    r = app_client.patch(f"/api/albums/{a['id']}", json={"date": YEAR, "place": BURSA})
    assert r.status_code == 200 and r.json()["date"]["kind"] == "year"
    p = photo(app_client, own_date)
    assert (p["date"]["text"], p["date_from_album"], p["place"]["name"]) == (
        "yaz 1975", False, "Bursa",
    )  # fmt: skip
    p = photo(app_client, own_place)
    assert (p["date"]["text"], p["place"]["name"], p["place_from_album"]) == (
        "1980", "Izmir", False,
    )  # fmt: skip
    p = photo(app_client, empty)
    assert p["date_from_album"] and p["place_from_album"]
    # the album's value changes: values it gave follow, photo-entered ones stay
    app_client.patch(f"/api/albums/{a['id']}", json={"date": {**YEAR, "text": "1981"}})
    assert photo(app_client, empty)["date"]["text"] == "1981"
    assert photo(app_client, own_date)["date"]["text"] == "yaz 1975"
    # cleared on the album: cleared where it came from the album only
    app_client.patch(f"/api/albums/{a['id']}", json={"date": {"kind": "none"}, "place": None})
    p = photo(app_client, empty)
    assert (p["date"]["kind"], p["place"], p["date_from_album"]) == ("none", None, False)
    assert photo(app_client, own_place)["place"]["name"] == "Izmir"


def test_a_photo_edit_wins_over_the_album_for_good(app_client: TestClient) -> None:
    [pid, other] = add_photos(app_client, 2)
    a = album(app_client, date=YEAR)
    app_client.post(f"/api/albums/{a['id']}/photos", json={"ids": [pid, other]})
    assert photo(app_client, pid)["date_from_album"] is True
    app_client.patch("/api/photos", json={"ids": [pid], "date": SUMMER})  # batch counts too
    app_client.patch(f"/api/albums/{a['id']}", json={"date": {**YEAR, "text": "1982"}})
    assert photo(app_client, pid)["date"]["text"] == "yaz 1975"
    assert photo(app_client, other)["date"]["text"] == "1982"


def test_exported_photos_keep_their_values_when_the_album_changes(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    a = album(app_client, date=YEAR)
    app_client.post(f"/api/albums/{a['id']}/photos", json={"ids": [pid]})
    set_status(app_client, pid, "exported")
    app_client.patch(f"/api/albums/{a['id']}", json={"date": {"kind": "none"}})
    assert photo(app_client, pid)["date"]["text"] == "1980"


def test_move_swaps_album_values_and_keeps_photo_values(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    first = album(app_client, date=YEAR, place=BURSA)
    second = album(app_client, name="Winter", date=SUMMER)
    app_client.post(f"/api/albums/{first['id']}/photos", json={"ids": [pid]})
    app_client.patch(f"/api/photos/{pid}", json={"place": IZMIR})
    jobs_before = _jobs(app_client)
    r = app_client.post(f"/api/albums/{second['id']}/photos", json={"ids": [pid]})
    assert r.status_code == 200 and r.json()[0]["album_id"] == second["id"]
    p = photo(app_client, pid)
    assert (p["date"]["text"], p["place"]["name"]) == ("yaz 1975", "Izmir")
    app_client.post("/api/albums/default/photos", json={"ids": [pid]})
    p = photo(app_client, pid)
    assert (p["album_id"], p["date"]["kind"], p["place"]["name"]) == ("default", "none", "Izmir")
    assert _jobs(app_client) == jobs_before  # nothing is rendered or detected again
    assert [x["id"] for x in app_client.get("/api/photos?album=default").json()["items"]] == [pid]


def _jobs(client: TestClient) -> int:
    with Session(engine_of(client)) as s:
        return s.scalar(select(func.count()).select_from(Job)) or 0


def test_move_is_all_or_nothing(app_client: TestClient) -> None:
    [a1, ready, exported] = add_photos(app_client, 3)
    set_status(app_client, ready, "ready")
    set_status(app_client, exported, "exported")
    target = album(app_client)["id"]
    r = app_client.post(f"/api/albums/{target}/photos", json={"ids": [a1, exported]})
    assert (r.status_code, r.json()["detail"]) == (409, "photo_exported")
    with Session(engine_of(app_client)) as s, s.begin():
        t = ExportTarget(kind="folder", name="t", config={})
        s.add(t)
        s.flush()
        s.add(Export(photo_id=a1, target_id=t.id, status="queued"))
    r = app_client.post(f"/api/albums/{target}/photos", json={"ids": [a1]})
    assert (r.status_code, r.json()["detail"]) == (409, "photo_export_open")
    with Session(engine_of(app_client)) as s, s.begin():
        s.query(Export).delete()
    r = app_client.post(f"/api/albums/{target}/photos", json={"ids": [a1, "nope"]})
    assert r.status_code == 404
    r = app_client.post(f"/api/albums/{target}/photos", json={"ids": [ready]})
    assert (r.status_code, photo(app_client, ready)["album_id"]) == (200, target)  # ready moves
    assert photo(app_client, ready)["status"] == "ready"
    assert app_client.post("/api/albums/nope/photos", json={"ids": [a1]}).status_code == 404
    assert photo(app_client, a1)["album_id"] == "default"  # all or nothing


def test_deleting_an_album_keeps_photos_and_their_values(app_client: TestClient) -> None:
    [pid] = add_photos(app_client)
    a = album(app_client, date=YEAR)
    app_client.post(f"/api/albums/{a['id']}/photos", json={"ids": [pid]})
    set_status(app_client, pid, "ready")
    assert app_client.delete(f"/api/albums/{a['id']}").status_code == 204
    p = photo(app_client, pid)
    assert (p["album_id"], p["date"]["text"], p["date_from_album"]) == ("default", "1980", False)


def test_photo_list_filters_by_album_and_several_statuses(app_client: TestClient) -> None:
    [rev, ready, exported] = add_photos(app_client, 3)
    a = album(app_client)["id"]
    app_client.post(f"/api/albums/{a}/photos", json={"ids": [rev]})
    for pid, st in ((rev, "review"), (ready, "ready"), (exported, "exported")):
        set_status(app_client, pid, st)

    def ids(q: str) -> list[str]:
        return [p["id"] for p in app_client.get(f"/api/photos?{q}").json()["items"]]

    assert ids("status=ready&status=exported") == [ready, exported]
    assert ids(f"status=ready&status=exported&album={a}") == []
    assert ids(f"album={a}") == [rev]
    assert ids("album=default") == [ready, exported]


def test_split_gives_new_photos_the_scan_album_and_its_values(
    app_client: TestClient, data_dir: Path
) -> None:
    a = album(app_client, date=YEAR)
    scan_id = add_scan(app_client, data_dir, THREE[:1])
    with Session(engine_of(app_client)) as s:
        scan = s.get_one(Scan, scan_id)
        scan.album_id = a["id"]
        s.commit()
        rect = {"cx": 600, "cy": 600, "w": 400, "h": 300, "angle": 0}
        split.apply_rects(s, data_dir, scan, [rect])
        [p] = s.scalars(select(Photo).where(Photo.scan_id == scan_id))
        assert (p.album_id, p.date_text, p.date_from_album) == (a["id"], "1980", True)


@pytest.fixture
def inline_imports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(jobs.HANDLERS, "import", jobs.noop)


def test_imports_carry_the_album_and_survive_its_deletion(
    app_client: TestClient, inline_imports: None
) -> None:
    a = album(app_client)["id"]
    r = app_client.post(
        f"/api/imports?album_id={a}", files=[("files", ("a.jpg", image("JPEG"), "image/jpeg"))]
    )
    assert r.status_code == 202
    [item] = r.json()["items"]
    imports.import_job(item["job"]["payload"])
    [b] = upload(app_client, ("b.jpg", image("JPEG"))).json()["items"]
    imports.import_job(b["job"]["payload"])
    with Session(engine_of(app_client)) as s:
        assert s.get_one(Scan, item["job"]["payload"]["scan_id"]).album_id == a
        assert s.get_one(Scan, b["job"]["payload"]["scan_id"]).album_id is None
    [c] = app_client.post(
        f"/api/imports?album_id={a}", files=[("files", ("c.jpg", image("JPEG"), "image/jpeg"))]
    ).json()["items"]
    app_client.delete(f"/api/albums/{a}")
    imports.import_job(c["job"]["payload"])  # deleted meanwhile: Default, not a failure
    with Session(engine_of(app_client)) as s:
        assert s.get_one(Scan, c["job"]["payload"]["scan_id"]).album_id is None
        assert s.get(Album, a) is None
    r = app_client.post(
        "/api/imports?album_id=nope", files=[("files", ("d.jpg", image("JPEG"), "image/jpeg"))]
    )
    assert (r.status_code, r.json()["detail"]) == (422, "album_not_found")


def test_back_to_edit_keeps_metadata_and_exported_stays(app_client: TestClient) -> None:
    """The Gallery's "Back to edit": ready -> review keeps album, date and place; an exported
    photo stays exported."""
    [ready, exported] = add_photos(app_client, 2)
    a = album(app_client, date=YEAR)
    app_client.post(f"/api/albums/{a['id']}/photos", json={"ids": [ready]})
    app_client.patch(f"/api/photos/{ready}", json={"place": IZMIR})
    set_status(app_client, ready, "ready")
    set_status(app_client, exported, "exported")
    r = app_client.patch(f"/api/photos/{ready}", json={"status": "review"})
    assert r.status_code == 200
    p = r.json()
    assert (p["status"], p["album_id"], p["date"]["text"], p["place"]["name"]) == (
        "review", a["id"], "1980", "Izmir",
    )  # fmt: skip
    r = app_client.patch(f"/api/photos/{exported}", json={"status": "review"})
    assert (r.status_code, r.json()["detail"]) == (409, "photo_exported")


def test_undo_restores_album_inherited_date_and_place(app_client: TestClient) -> None:
    """L1: reverting a photo field with `*_from_album: true` clears the photo's own value and
    re-inherits from its album, so subsequent album edits and moves keep updating it."""
    [p1, p2] = add_photos(app_client, 2)
    a1 = album(app_client, name="First", date=YEAR, place=BURSA)
    a2 = album(app_client, name="Second", date=SUMMER, place=IZMIR)
    app_client.post(f"/api/albums/{a1['id']}/photos", json={"ids": [p1, p2]})
    assert photo(app_client, p1)["date_from_album"] is True
    assert photo(app_client, p1)["place_from_album"] is True

    # User overwrites both fields on p1 -> they become photo-own values
    app_client.patch(f"/api/photos/{p1}", json={"date": SUMMER, "place": IZMIR})
    after_edit = photo(app_client, p1)
    assert (after_edit["date"]["text"], after_edit["date_from_album"]) == ("yaz 1975", False)
    assert (after_edit["place"]["name"], after_edit["place_from_album"]) == ("Izmir", False)

    # Undo restores inheritance on both fields (works for ready photos too)
    set_status(app_client, p1, "ready")
    r_date = app_client.patch(f"/api/photos/{p1}", json={"date": None, "date_from_album": True})
    assert r_date.status_code == 200
    assert (r_date.json()["date"]["text"], r_date.json()["date_from_album"]) == ("1980", True)
    r_place = app_client.patch(f"/api/photos/{p1}", json={"place": None, "place_from_album": True})
    assert r_place.status_code == 200
    assert (r_place.json()["place"]["name"], r_place.json()["place_from_album"]) == ("Bursa", True)

    # Later album bulk update and album move both follow the restored inherited fields
    set_status(app_client, p1, "review")
    app_client.patch(f"/api/albums/{a1['id']}", json={"date": {**YEAR, "text": "1981"}})
    assert photo(app_client, p1)["date"]["text"] == "1981"
    app_client.post(f"/api/albums/{a2['id']}/photos", json={"ids": [p1]})
    moved = photo(app_client, p1)
    assert (moved["date"]["text"], moved["date_from_album"]) == ("yaz 1975", True)
    assert (moved["place"]["name"], moved["place_from_album"]) == ("Izmir", True)

    # Photo in Default album (no bulk values): restoring inheritance clears cleanly
    app_client.post("/api/albums/default/photos", json={"ids": [p2]})
    app_client.patch(f"/api/photos/{p2}", json={"date": SUMMER, "place": IZMIR})
    r_def = app_client.patch(
        "/api/photos",
        json={
            "ids": [p2],
            "date": None,
            "date_from_album": True,
            "place": None,
            "place_from_album": True,
        },
    )
    assert r_def.status_code == 200
    p2_out = r_def.json()[0]
    assert (p2_out["date"]["kind"], p2_out["date_from_album"]) == ("none", False)
    assert (p2_out["place"], p2_out["place_from_album"]) == (None, False)

    # Contradictory value + *_from_album: true is rejected with 422
    assert (
        app_client.patch(
            f"/api/photos/{p1}", json={"date": YEAR, "date_from_album": True}
        ).status_code
        == 422
    )
    assert (
        app_client.patch(
            f"/api/photos/{p1}", json={"place": BURSA, "place_from_album": True}
        ).status_code
        == 422
    )
