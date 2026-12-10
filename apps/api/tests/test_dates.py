import pytest
from immascan_api import dates


@pytest.mark.parametrize(
    ("kind", "a", "b"),
    [
        ("none", None, None),
        ("exact", "1975-06-12", "1975-06-12"),
        ("month", "1976-02-01", "1976-02-29"),
        ("year", "1975-01-01", "1975-12-31"),
        ("decade", "1970-01-01", "1979-12-31"),
        ("season", "1975-06-01", "1975-08-31"),
        ("season", "1974-12-01", "1975-02-28"),  # winter is named by the year it ends in
        ("range", "1970-05-01", "1975-02-03"),
    ],
)
def test_canonical_ranges_are_valid(kind: str, a: str | None, b: str | None) -> None:
    assert dates.validate(kind, a, b)


@pytest.mark.parametrize(
    ("kind", "a", "b"),
    [
        ("none", "1975-01-01", None),
        ("exact", "1975-06-12", "1975-06-13"),
        ("exact", "1975-02-30", "1975-02-30"),
        ("exact", None, None),
        ("month", "1975-02-01", "1975-02-29"),  # not a leap year
        ("year", "1975-01-01", "1976-12-31"),
        ("decade", "1971-01-01", "1980-12-31"),
        ("season", "1975-05-01", "1975-07-31"),
        ("season", "1975-12-01", "1976-02-28"),  # 1976 is a leap year
        ("range", "1975-06-02", "1975-06-01"),
        ("range", "1975", "1976"),
        ("exact", "2026-W50-4", "2026-W50-4"),  # ISO week dates parse but are not stored
        ("exact", "20260612", "20260612"),
    ],
)
def test_malformed_ranges_are_invalid(kind: str, a: str | None, b: str | None) -> None:
    assert not dates.validate(kind, a, b)


def test_labels() -> None:
    assert dates.label("none", None, None) is None
    assert dates.label("exact", "1975-06-12", "1975-06-12") == "1975-06-12"
    assert dates.label("month", "1975-06-01", "1975-06-30") == "1975-06"
    assert dates.label("year", "1975-01-01", "1975-12-31") == "1975"
    assert dates.label("decade", "1970-01-01", "1979-12-31") == "1970s"
    assert dates.label("season", "1974-12-01", "1975-02-28") == "winter 1975"
    assert dates.label("season", "1975-06-01", "1975-08-31") == "summer 1975"
    assert dates.label("range", "1970-01-01", "1975-12-31") == "1970-01-01/1975-12-31"


def test_circa_range_label_needs_the_circa_text() -> None:
    a, b = "1973-01-01", "1977-12-31"
    for text in ("circa 1975", "~1975", "ca. 1975", "yaklaşık 1975", "1975 civarı"):
        assert dates.label("range", a, b, text) == "circa 1975"
    assert dates.label("range", a, b, "1973-1977") == "1973-01-01/1977-12-31"  # a real range
    assert dates.label("range", a, b) == "1973-01-01/1977-12-31"
    assert dates.label("range", a, "1978-12-31", "circa 1975") == "1973-01-01/1978-12-31"
