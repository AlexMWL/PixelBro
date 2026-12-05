"""
Holidays and well-known observances (US household), computed for any year, so PixelBro knows which ones are near.

Fixed-date ones are listed by month/day; the moving ones are worked out (Easter by the Anonymous Gregorian algorithm,
the "nth weekday of the month" ones, Thanksgiving and its neighbours). Hanukkah and Lunar New Year follow other
calendars, so they come from a small table of known dates.
"""
import datetime as _dt
from typing import Dict, List, Optional, Tuple

Date = _dt.date

# Shown when someone asks what's coming up, never brought up unprompted
LISTED_ONLY = {"Black Friday", "Groundhog Day", "Columbus Day / Indigenous Peoples' Day", "Good Friday", "Earth Day"}

# (month, day, name)
_FIXED: List[Tuple[int, int, str]] = [
    (1, 1, "New Year's Day"),
    (2, 2, "Groundhog Day"),
    (2, 14, "Valentine's Day"),
    (3, 17, "St. Patrick's Day"),
    (4, 1, "April Fools' Day"),
    (4, 22, "Earth Day"),
    (5, 5, "Cinco de Mayo"),
    (6, 19, "Juneteenth"),
    (7, 4, "Independence Day"),
    (10, 31, "Halloween"),
    (11, 11, "Veterans Day"),
    (12, 24, "Christmas Eve"),
    (12, 25, "Christmas Day"),
    (12, 31, "New Year's Eve"),
]

# Other calendars: first day (evening start for Hanukkah)
_TABLE: Dict[str, Dict[int, Tuple[int, int]]] = {
    "Hanukkah begins": {2025: (12, 14), 2026: (12, 4), 2027: (12, 24), 2028: (12, 12), 2029: (12, 1), 2030: (12, 20)},
    "Lunar New Year": {2025: (1, 29), 2026: (2, 17), 2027: (2, 6), 2028: (1, 26), 2029: (2, 13), 2030: (2, 3)},
}


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> Date:
    """n-th (1-based) weekday (Mon=0) of the month; n=-1 is the last one."""
    if n > 0:
        d = Date(year, month, 1)
        d += _dt.timedelta(days=(weekday - d.weekday()) % 7)
        return d + _dt.timedelta(weeks=n - 1)
    nxt = Date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - _dt.timedelta(days=1)
    return d - _dt.timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year: int) -> Date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return Date(year, month, day)


def for_year(year: int) -> List[Tuple[Date, str]]:
    out = [(Date(year, m, d), name) for m, d, name in _FIXED]
    easter = _easter(year)
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    out += [
        (_nth_weekday(year, 1, 0, 3), "Martin Luther King Jr. Day"),
        (_nth_weekday(year, 2, 0, 3), "Presidents' Day"),
        (easter - _dt.timedelta(days=2), "Good Friday"),
        (easter, "Easter"),
        (_nth_weekday(year, 5, 6, 2), "Mother's Day"),
        (_nth_weekday(year, 5, 0, -1), "Memorial Day"),
        (_nth_weekday(year, 6, 6, 3), "Father's Day"),
        (_nth_weekday(year, 9, 0, 1), "Labor Day"),
        (_nth_weekday(year, 10, 0, 2), "Columbus Day / Indigenous Peoples' Day"),
        (thanksgiving, "Thanksgiving"),
        (thanksgiving + _dt.timedelta(days=1), "Black Friday"),
    ]
    for name, years in _TABLE.items():
        if year in years:
            out.append((Date(year, *years[year]), name))
    # Daylight saving (US): second Sunday of March, first Sunday of November
    out.append((_nth_weekday(year, 3, 6, 2), "Daylight saving time starts (clocks forward)"))
    out.append((_nth_weekday(year, 11, 6, 1), "Daylight saving time ends (clocks back)"))
    return sorted(out)


def upcoming(today: Optional[Date] = None, days: int = 30) -> List[Dict[str, object]]:
    """Holidays from today up to `days` ahead: [{name, date, days_away}], soonest first."""
    today = today or Date.today()
    end = today + _dt.timedelta(days=days)
    items = [x for y in (today.year, today.year + 1) for x in for_year(y) if today <= x[0] <= end]
    return [{"name": n, "date": d, "days_away": (d - today).days} for d, n in sorted(items)]


def when(days_away: int, d: Date) -> str:
    if days_away == 0:
        return "today"
    if days_away == 1:
        return "tomorrow"
    if days_away < 7:
        return f"this {d.strftime('%A')} ({days_away} days)"
    return f"{d.strftime('%a %b')} {d.day} ({days_away} days away)"
