"""Restoration presets (m20): the automatic pick and what each preset does, on synthetic prints."""

import hashlib
import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import restore
from immascan_api.models import Photo
from numpy.typing import NDArray
from test_restore import delta_e, faded_scan, idle, row, scene, unfaded

Rgb = NDArray[np.float32]


def grey(rgb: Rgb) -> Rgb:
    return np.repeat(rgb.mean(2, keepdims=True), 3, 2).astype(np.float32)


def toned(rgb: Rgb) -> Rgb:
    """A brown-toned monochrome print of `rgb`."""
    g = rgb.mean(2, keepdims=True)
    return np.concatenate([g + 0.04, g * 0.86 + 0.03, g * 0.66 + 0.02], 2).clip(0, 1)


PRINTS: dict[str, Rgb] = {
    "good": scene(),
    "faded": (scene() * [0.62, 0.6, 0.58] + [0.2, 0.19, 0.17]).astype(np.float32),  # flat
    "yellowed": (scene() * [0.85, 0.8, 0.62] + [0.1, 0.09, 0.05]).astype(np.float32),
    "sepia": toned(scene() * 0.6 + 0.25).astype(np.float32),  # toned and flat
    "grey": (grey(scene()) * 0.7 + 0.12).astype(np.float32),
    "dark": (scene() * 0.3).astype(np.float32),
    "magenta": (scene() * [1.0, 0.5, 0.8] + [0.12, 0.0, 0.08]).clip(0, 1).astype(np.float32),
}
PRINTED_DARK = (scene() ** 1.8).astype(np.float32)  # sunk midtones, whites kept: no stretch helps


@pytest.mark.parametrize(
    ("kind", "preset", "reason"),
    [
        ("good", None, "fine"),
        ("faded", "faded", "faded"),
        ("sepia", "sepia", "toned"),
        ("grey", "bw", "grey"),
        ("dark", "faded", "dark"),  # never Dark: the user preferred Faded colour on them
        ("magenta", "cast", "cast"),
        ("yellowed", "cast", "cast"),  # a colour print gone yellow, not a sepia print
    ],
)
def test_the_pick_names_the_preset_and_why(kind: str, preset: str | None, reason: str) -> None:
    pick = restore.pick_preset(PRINTS[kind])
    assert (pick.preset, pick.reason) == (preset, reason)


def lab(rgb: Rgb) -> Rgb:
    return np.asarray(cv2.cvtColor(np.clip(rgb, 0, 1).astype(np.float32), cv2.COLOR_RGB2Lab))


def run(rgb: Rgb, preset: str, keep_tone: bool | None = None) -> Rgb:
    params = restore.colour_params(rgb, None, preset, keep_tone)  # type: ignore[arg-type]
    x = pyvips.Image.new_from_array(rgb).copy(interpretation="srgb")
    return np.asarray(restore.apply_colour(x, params, clahe=False).numpy() / 255, np.float32)


def tone(rgb: Rgb) -> tuple[float, float]:
    """(Hue angle in degrees, chroma) of the mean a*/b*: the print's overall tint."""
    a, b = lab(rgb)[..., 1].mean(), lab(rgb)[..., 2].mean()
    return float(np.degrees(np.arctan2(b, a))), float(np.hypot(a, b))


def l_range(rgb: Rgb) -> float:
    lo, hi = np.percentile(lab(rgb)[..., 0], [1, 99])
    return float(hi - lo)


def test_sepia_keeps_its_tone_and_gets_its_contrast_back() -> None:
    before = PRINTS["sepia"]
    out = run(before, "sepia")
    assert l_range(out) > l_range(before) + 20
    (h0, c0), (h1, c1) = tone(before), tone(out)
    assert abs(h1 - h0) < 8 and c1 > 0.7 * c0


def test_sepia_to_neutral_and_black_and_white_are_grey() -> None:
    assert tone(run(PRINTS["sepia"], "sepia", keep_tone=False))[1] < 1.5
    tinted = (PRINTS["grey"] * [1.0, 0.97, 0.88]).astype(np.float32)
    out = run(tinted, "bw")
    assert np.hypot(lab(out)[..., 1], lab(out)[..., 2]).mean() < 1.5
    assert l_range(out) > 90


@pytest.mark.parametrize("preset", list(restore.PRESETS))
def test_keep_tone_is_an_option_of_every_preset(preset: str) -> None:
    yellowed = PRINTS["yellowed"]  # b* well above 0
    if preset in ("faded", "cast", "bw"):  # these neutralise the tone by default (the scene: 3.7)
        assert tone(run(yellowed, preset))[1] < 5
    kept = run(yellowed, preset, keep_tone=True)
    assert tone(kept)[1] > 0.6 * tone(yellowed)[1]
    assert abs(tone(kept)[0] - tone(yellowed)[0]) < 8  # the same hue


def test_dark_lifts_the_midtones() -> None:
    dark = PRINTED_DARK
    out = run(dark, "dark")
    assert lab(out)[..., 0].mean() > lab(dark)[..., 0].mean() + 15
    assert lab(run(dark, "faded"))[..., 0].mean() < lab(out)[..., 0].mean() - 10  # no stretch
    under = PRINTS["dark"]  # underexposed: the stretch alone gives its median back, no lift
    assert restore.colour_params(under, None, "dark")["lift"] == 1


@pytest.mark.parametrize("kind", ["magenta", "yellowed"])
def test_strong_cast_is_removed(kind: str) -> None:
    # a cast the stretch already undoes: Strong colour cast stays close (it also takes the
    # scene's own tint, m25); where it beats Faded colour: test_aged (dye fade)
    cast, faded = run(PRINTS[kind], "cast"), run(PRINTS[kind], "faded")
    assert delta_e(scene(), cast) < min(5, delta_e(scene(), faded) + 2)


def test_gentler_end_points_clip_less() -> None:
    def clipped(rgb: Rgb) -> float:
        return float(((rgb <= 0.5 / 255) | (rgb >= 254.5 / 255)).any(2).mean())

    flat = PRINTS["grey"] + np.random.default_rng(3).normal(0, 0.03, PRINTS["grey"].shape)
    flat = flat.clip(0, 1).astype(np.float32)
    assert clipped(run(flat, "bw")) < 0.6 * clipped(run(flat, "faded"))


def test_presets_change_the_version_key_and_the_pick_does_not(data_dir: Path) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    cv2.imwrite(str(folder / "master.tif"), (scene() * 255).astype(np.uint8))
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0)

    def key(**colour: Any) -> str:
        photo.colour = colour
        return restore.version_key(data_dir, photo)

    assert key(preset="bw") != key() != key(keep_tone=True)
    pick = restore.pick_preset(scene()).model_dump()
    assert key(pick=pick) == key()


def test_auto_on_applies_the_picked_preset_and_keeps_the_pick(
    app_client: TestClient, data_dir: Path
) -> None:
    app_client.put("/api/settings/auto_colour", json={"enabled": True})
    [photo] = faded_scan(app_client, data_dir, None)
    colour = app_client.get(f"/api/photos/{photo.id}").json()["colour"]
    assert colour["enabled"] and colour["preset"] == "cast"  # yellowed hard: a strong cast
    assert colour["pick"]["preset"] == "cast" and colour["pick"]["reason"] == "cast"
    url = f"/api/photos/{photo.id}"
    forged = colour["pick"] | {"preset": "dark", "reason": "dark"}
    body = app_client.patch(url, json={"colour": colour | {"preset": "bw", "pick": forged}}).json()
    assert body["colour"]["preset"] == "bw"
    assert body["colour"]["pick"] == colour["pick"]  # the server's own choice stays, as it was
    idle(app_client)
    assert row(app_client, photo.id).colour["pick"] == colour["pick"]  # type: ignore[index]


def test_auto_off_suggests_nothing(app_client: TestClient, data_dir: Path) -> None:
    [photo] = faded_scan(app_client, data_dir, None)
    colour = app_client.get(f"/api/photos/{photo.id}").json()["colour"]
    assert not colour["enabled"] and colour["pick"] is None


def test_unknown_preset_is_refused(app_client: TestClient, data_dir: Path) -> None:
    [photo] = faded_scan(app_client, data_dir, None)
    res = app_client.patch(f"/api/photos/{photo.id}", json={"colour": {"preset": "vivid"}})
    assert res.status_code == 422


def test_preview_table_follows_the_preset(data_dir: Path) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    cv2.imwrite(str(folder / "master.tif"), (PRINTS["sepia"] * 255).astype(np.uint8)[..., ::-1])
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0)
    tables = []
    for preset in ("faded", "sepia"):
        c = restore.ColourIn(preset=preset)
        tables.append(restore.colour_lut(c, restore.stats(data_dir, photo, c)))
    assert not np.array_equal(*tables)


def test_unfaded_prints_keep_their_look(data_dir: Path) -> None:
    """With auto correction on, the colour prints in good condition get no preset at all."""
    for kind in ("good", "sky over sand"):
        assert restore.pick_preset(unfaded(kind)).preset is None, kind


def test_the_lift_is_an_advanced_step_of_every_preset() -> None:
    dark = PRINTED_DARK
    auto = restore.colour_params(dark, None, "dark")["lift"]
    assert 0.5 <= auto < 1
    assert restore.colour_params(dark, restore.AdvancedIn(lift=0.9), "dark")["lift"] == 0.9
    assert restore.colour_params(dark, restore.AdvancedIn(lift=0.7))["lift"] == 0.7  # Faded too
    assert restore.colour_params(dark)["lift"] == 1


def test_advanced_values_follow_the_preset(app_client: TestClient, data_dir: Path) -> None:
    [photo] = faded_scan(app_client, data_dir, None)
    url = f"/api/photos/{photo.id}/colour/auto"
    faded, bw = app_client.get(url).json(), app_client.get(url, params={"preset": "bw"}).json()
    assert (faded["black_pct"], faded["white_pct"], faded["lift"]) == (0.5, 99.5, 1)
    assert (bw["black_pct"], bw["white_pct"]) == (0.1, 99.9)
    kept = app_client.get(url, params={"preset": "faded", "keep_tone": True}).json()
    assert kept["balance"] == 0 and kept["gamma"] == [1, 1, 1]  # keeping the tone skips them
    assert app_client.get(url, params={"preset": "vivid"}).status_code == 422


def test_preview_table_is_finer_for_a_lift(app_client: TestClient, data_dir: Path) -> None:
    [photo] = faded_scan(app_client, data_dir, None)
    url = f"/api/photos/{photo.id}/colour/lut"
    assert app_client.post(url, json={}).headers["x-lut-size"] == str(restore.LUT_SIZE)
    res = app_client.post(url, json={"preset": "dark"})
    assert res.headers["x-lut-size"] == str(restore.LUT_FINE)
    assert len(res.content) == restore.LUT_FINE**3 * 3


@pytest.mark.parametrize(
    ("setting", "album", "auto", "enabled", "preset"),
    [
        ("auto", None, True, True, "cast"),  # the pick decides (a hard yellow fade)
        ("sepia", None, True, True, "sepia"),  # the global default preset replaces the pick
        ("sepia", "bw", True, True, "bw"),  # the album's beats the global one
        ("auto", "dark", True, True, "dark"),  # by hand (an album) Dark still applies
        ("bw", None, False, False, "bw"),  # off: nothing applied, the picker starts there
        ("auto", None, False, False, "faded"),
    ],
)
def test_default_preset_per_album_and_globally(
    app_client: TestClient,
    data_dir: Path,
    setting: str,
    album: str | None,
    auto: bool,
    enabled: bool,
    preset: str,
) -> None:
    body = {"enabled": auto, "preset": setting}
    assert app_client.put("/api/settings/auto_colour", json=body).json() == {
        **body,
        "keep_tone": "preset",
    }
    album_id = None
    if album:
        body = {"name": "A", "presets": {"colour_preset": album}}
        album_id = app_client.post("/api/albums", json=body).json()["id"]
    [photo] = faded_scan(app_client, data_dir, None, album_id)
    colour = app_client.get(f"/api/photos/{photo.id}").json()["colour"]
    assert (colour["enabled"], colour["preset"]) == (enabled, preset)
    assert (colour["pick"] is not None) == (auto and setting == "auto" and album is None)


def test_default_preset_is_validated(app_client: TestClient) -> None:
    off = {"enabled": False, "preset": "auto", "keep_tone": "preset"}
    assert app_client.get("/api/settings/auto_colour").json() == off
    bad = {"enabled": True, "preset": "vivid"}
    assert app_client.put("/api/settings/auto_colour", json=bad).status_code == 422
    res = app_client.post("/api/albums", json={"name": "A", "presets": {"colour_preset": "x"}})
    assert res.status_code == 422


# colour_params of GOLDEN_PRINT as e7a7df4 (before m20) computed it: the Faded preset must keep them
GOLDEN = {
    "lo": [0.03999999165534973, 0.029999971389770508, 0.019999980926513672],
    "hi": [0.9900000095367432, 0.9300000071525574, 0.8199999928474426],
    "gain": [1.0318353176116943, 1.0, 1.1047618389129639],
    "gamma": [1.0066519975662231, 0.9996646046638489, 0.9932148456573486],
    "l": [0.030517578125, 100.0],
    "ab": [-0.1463278830051422, -0.2795976400375366],
    "fade": [0.10476183891296387],
}


def golden_print() -> Rgb:
    """Yellowed paper border around the scene with a per-channel gamma cast: every step works."""
    rgb = np.full((640, 940, 3), (0.93, 0.9, 0.72), np.float32)
    cast = scene() ** np.array([0.9, 1.1, 1.5])
    rgb[20:-20, 20:-20] = cast * [0.95, 0.9, 0.8] + [0.04, 0.03, 0.02]
    return rgb


@pytest.mark.parametrize("preset", [None, "faded"])
def test_faded_preset_computes_what_it_did_before_m20(preset: str | None) -> None:
    rgb = golden_print()
    p = restore.colour_params(rgb) if preset is None else restore.colour_params(rgb, None, "faded")
    for key, want in GOLDEN.items():
        assert np.ravel(p[key]) == pytest.approx(want, rel=1e-6, abs=1e-9), key
    assert (p["lift"], p["sat"], p["keep"]) == (1.0, 1.0, False)


# sha256 of the 8-bit render of golden_print() with the default settings, as e7a7df4 made it
GOLDEN_PIXELS = "3db6b30f04d3a123c693e30cd3b3b70ae6af0dbdf975aa23dcaf3bb5a99a8990"


def test_faded_preset_renders_the_pixels_it_did_before_m20() -> None:
    """Parameters alone miss a change in `apply_colour`: the pixels are pinned too. On a failure
    after a libvips upgrade, re-capture it; after a pixel change, bump PIPELINE as well."""
    rgb = golden_print()
    out = restore.global_colour(pyvips.Image.new_from_array(rgb), restore.ColourIn(),
                                restore.colour_params(rgb))  # fmt: skip
    got = hashlib.sha256(np.ascontiguousarray(out.numpy()).tobytes()).hexdigest()
    assert got == GOLDEN_PIXELS


def test_old_settings_keep_their_cache_key(data_dir: Path) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    cv2.imwrite(str(folder / "master.tif"), (scene() * 255).astype(np.uint8))
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0)
    photo.colour = restore.ColourOut(strength=80).model_dump()  # stored now, as before m20
    # the key as e7a7df4 built it: no preset, no tone, the Advanced fields of then
    adv = dict.fromkeys(["black_pct", "white_pct", "balance", "gamma_r", "gamma_g", "gamma_b",
                         "l_black", "l_white", "clahe_clip"])  # fmt: skip
    colour = {"enabled": True, "strength": 80, "clahe": False, "advanced": adv}
    st = (folder / "master.tif").stat()
    raw = [restore.PIPELINE, photo.master_path, st.st_size, st.st_mtime_ns, 0, colour, None]
    old = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:32]
    assert restore.version_key(data_dir, photo) == old


def test_the_pick_carries_the_limits_it_was_judged_by() -> None:
    limits = restore.pick_preset(PRINTS["dark"]).limits
    assert limits["dark"] == restore.DARK_L and limits["sepia_tone"] == restore.SEPIA_TONE
    assert set(limits) >= {"cast_tone", "cast_chroma", "faded_white", "faded_chroma", "fade"}


def scan_with(
    client: TestClient, data: Path, setting: dict[str, Any], album: dict[str, Any] | None,
    scan_auto: bool | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The colour a photo of a hard-faded scan gets under these defaults."""
    assert client.put("/api/settings/auto_colour", json=setting).status_code == 200
    album_id = None
    if album is not None:
        album_id = client.post("/api/albums", json={"name": "A", "presets": album}).json()["id"]
    [photo] = faded_scan(client, data, scan_auto, album_id)
    return client.get(f"/api/photos/{photo.id}").json()["colour"]  # type: ignore[no-any-return]


def test_an_album_set_to_auto_beats_a_fixed_global_preset(
    app_client: TestClient, data_dir: Path
) -> None:
    colour = scan_with(app_client, data_dir, {"enabled": True, "preset": "sepia"},
                       {"colour_preset": "auto"})  # fmt: skip
    assert colour["enabled"] and colour["pick"]["preset"] == colour["preset"] == "cast"


def test_a_scan_switched_off_keeps_the_fixed_preset_unapplied(
    app_client: TestClient, data_dir: Path
) -> None:
    colour = scan_with(app_client, data_dir, {"enabled": True, "preset": "sepia"}, None, False)
    assert (colour["enabled"], colour["preset"], colour["pick"]) == (False, "sepia", None)


def test_an_album_from_before_m20_follows_the_setting(
    app_client: TestClient, data_dir: Path
) -> None:
    colour = scan_with(app_client, data_dir, {"enabled": True, "preset": "bw"}, {"dpi": 600})
    assert (colour["enabled"], colour["preset"]) == (True, "bw")  # no colour_preset stored


def test_presets_that_look_alike_on_a_photo_are_named(
    app_client: TestClient, data_dir: Path
) -> None:
    [photo] = faded_scan(app_client, data_dir, None)
    res = app_client.get(f"/api/photos/{photo.id}/colour/presets")
    alike = res.json()["alike"]
    assert set(alike) == set(restore.PRESETS)
    assert all(p in alike[q] for p in alike for q in alike[p])  # both ways
    assert "bw" not in alike["faded"]  # a colour print: Black and white takes its colour
    assert app_client.get("/api/photos/nope/colour/presets").status_code == 404


def test_dark_is_the_same_as_faded_on_a_print_that_is_not_dark(data_dir: Path) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    cv2.imwrite(str(folder / "master.tif"), (PRINTS["faded"] * 255).astype(np.uint8)[..., ::-1])
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0)

    class NoSettings:  # the default tone: no album, no setting
        def get(self, *_: object) -> None:
            return None

    alike = restore.alike_presets(NoSettings(), data_dir, photo)  # type: ignore[arg-type]
    assert "dark" in alike["faded"] and "faded" in alike["dark"]  # nothing dark to lift
    assert "sepia" not in alike["faded"]  # its tone kept: still yellow-brown
    dark = PRINTED_DARK
    cv2.imwrite(str(folder / "master.tif"), (dark * 255).astype(np.uint8)[..., ::-1])
    assert "dark" not in restore.alike_presets(NoSettings(), data_dir, photo)["faded"]  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("colour", "moved"),
    [
        ({"preset": "faded"}, False),
        ({"preset": "bw"}, False),
        ({"preset": "cast"}, True),
        ({"preset": "dark"}, True),
        ({"preset": "sepia"}, True),  # keeps its tone
        ({"preset": "sepia", "keep_tone": False}, False),
        ({"preset": "faded", "keep_tone": True}, True),
    ],
)
def test_looks_m25_changed_never_reuse_older_renders(
    data_dir: Path, colour: dict[str, Any], moved: bool
) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    cv2.imwrite(str(folder / "master.tif"), (scene() * 255).astype(np.uint8))
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0)
    photo.colour = restore.ColourOut.model_validate(colour).model_dump()
    key = restore.version_key(data_dir, photo)
    dumped = restore.ColourOut.model_validate(colour).model_dump(exclude={"pick"})
    dumped["advanced"]["clahe_clip"] = None
    del dumped["advanced"]["lift"]
    for drop, default in (("preset", "faded"), ("keep_tone", None)):
        if dumped[drop] == default:
            del dumped[drop]
    st = (folder / "master.tif").stat()
    raw = [restore.PIPELINE, photo.master_path, st.st_size, st.st_mtime_ns, 0, dumped, None]
    before = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:32]
    assert (key != before) is moved
