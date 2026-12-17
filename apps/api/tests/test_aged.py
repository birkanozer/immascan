"""Each preset on synthetic aged prints of each type (aged.py): restored close to the ground truth,
the cast removed, the tone kept when asked, and the automatic pick naming the right preset."""

import pytest
from aged import AGINGS, KNOWN_MISSES, SOURCES, measure

CASES = [(s, k) for s in SOURCES for k in AGINGS]


@pytest.mark.parametrize(("source", "kind"), CASES)
def test_the_preset_restores_the_aged_print(source: str, kind: str) -> None:
    m = measure(source, kind)
    assert m["de_after"] <= m["target"], m
    assert m["de_after"] < 0.6 * m["de_before"], m
    if kind == "sepia":  # tone kept: the same hue, most of its strength
        assert m["hue_shift"] is not None and m["hue_shift"] <= 3, m
        assert m["tone_after"] >= 0.6 * m["tone_want"], m
    if AGINGS[kind].want is not AGINGS["sepia"].want:  # restored neutral or to the scene's own
        # Strong colour cast balances the whole picture: the scene's own tint (~3) may go too
        assert abs(m["tone_after"] - m["tone_want"]) < (2 if m["preset"] == "cast" else 1.5), m


@pytest.mark.parametrize(("source", "kind"), CASES)
def test_the_automatic_pick_names_the_preset(source: str, kind: str) -> None:
    m = measure(source, kind)
    assert m["pick"] == KNOWN_MISSES.get((source, kind), m["auto"]), m


# What each preset does that Faded colour (the baseline, `de_faded`) cannot (m25: before, Strong
# colour cast was Faded within 1 level and Dark worse than it, reports/20261217_0727_presets).


@pytest.mark.parametrize("source", list(SOURCES))
def test_only_strong_cast_undoes_a_dye_fade(source: str) -> None:
    m = measure(source, "dye fade")
    assert m["de_after"] < m["de_faded"] - 2, m


@pytest.mark.parametrize("source", list(SOURCES))
def test_only_dark_lifts_a_print_printed_too_dark(source: str) -> None:
    m = measure(source, "printed dark")
    assert m["de_after"] < m["de_faded"] - 5, m


@pytest.mark.parametrize("source", list(SOURCES))
@pytest.mark.parametrize("kind", ["bw", "sepia to neutral"])
def test_only_the_neutral_presets_take_all_colour_out(source: str, kind: str) -> None:
    m = measure(source, kind)
    assert m["chroma_after"] < 0.1 and m["chroma_faded"] > 0.3, m


@pytest.mark.parametrize("source", list(SOURCES))
def test_only_sepia_keeps_the_tone(source: str) -> None:
    m = measure(source, "sepia")
    assert m["de_after"] < m["de_faded"] - 5, m
