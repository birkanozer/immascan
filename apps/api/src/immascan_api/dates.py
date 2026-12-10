"""Fuzzy photo dates. Every kind except `none` is stored as an inclusive ISO day range."""

import calendar
from datetime import date

SEASONS = {3: "spring", 6: "summer", 9: "autumn", 12: "winter"}  # meteorological, by start month


def _day(s: str | None) -> date | None:
    try:
        d = date.fromisoformat(s) if s else None
    except ValueError:
        return None
    return d if d and d.isoformat() == s else None  # fromisoformat also takes 2026-W50-4


def validate(kind: str, from_: str | None, to: str | None) -> bool:
    """True when `from_`/`to` are the canonical range of `kind` (the client computes it)."""
    if kind == "none":
        return from_ is None and to is None
    a, b = _day(from_), _day(to)
    if a is None or b is None or a > b:
        return False
    match kind:
        case "exact":
            return a == b
        case "month":
            return (
                a.day == 1
                and (b.year, b.month) == (a.year, a.month)
                and b.day == (calendar.monthrange(a.year, a.month)[1])
            )
        case "year":
            return (a.month, a.day, b.month, b.day) == (1, 1, 12, 31) and a.year == b.year
        case "decade":
            return (a.month, a.day, b.month, b.day) == (1, 1, 12, 31) and (
                a.year % 10 == 0 and b.year == a.year + 9
            )
        case "season":
            end_year, end_month = divmod(a.year * 12 + a.month - 1 + 2, 12)
            return (
                a.month in SEASONS
                and a.day == 1
                and (b.year, b.month) == (end_year, end_month + 1)
                and b.day == calendar.monthrange(b.year, b.month)[1]
            )
        case "range":
            return True
    return False


CIRCA = ("circa", "ca.", "c.", "~", "yaklaş", "civar")  # what the web parser accepts


def label(kind: str, from_: str | None, to: str | None, text: str | None = None) -> str | None:
    """Canonical English text for export (`1975`, `summer 1975`, `1970s`); None for no date.
    A five-year range typed as circa (`text`) reads `circa 1975`."""
    if kind == "none" or not from_ or not to:
        return None
    match kind:
        case "exact":
            return from_
        case "month":
            return from_[:7]
        case "year":
            return from_[:4]
        case "decade":
            return f"{from_[:4]}s"
        case "season":
            # winter is named by the year it ends in
            return f"{SEASONS[int(from_[5:7])]} {to[:4]}"
        case _:
            if (
                text
                and any(w in text.casefold() for w in CIRCA)
                and from_.endswith("-01-01")
                and to.endswith("-12-31")
                and int(to[:4]) - int(from_[:4]) == 4
            ):
                return f"circa {int(from_[:4]) + 2}"
            return f"{from_}/{to}"
