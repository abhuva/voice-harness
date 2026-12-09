"""Dates, durations, and date formatting for Bases expressions."""

from calendar import isleap, monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re


_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})?)?\Z")
_DURATION = re.compile(r"\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*([A-Za-z]+)")
_MONTHS = {"y": 12, "year": 12, "M": 1, "month": 1}
_SECONDS = {"w": 604800, "week": 604800, "d": 86400, "day": 86400, "h": 3600, "hour": 3600,
            "m": 60, "minute": 60, "s": 1, "second": 1, "ms": .001, "millisecond": .001}


@dataclass(frozen=True)
class Duration:
    months: float = 0
    seconds: float = 0

    def scale(self, factor):
        return Duration(self.months * factor, self.seconds * factor)

    def total_seconds(self):
        return self.months * 365.2425 / 12 * 86400 + self.seconds


def parse_date(value):
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _ISO.fullmatch(value):
        try:
            return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def parse_duration(value):
    if isinstance(value, Duration):
        return value
    if not isinstance(value, str):
        return None
    value = value.strip()
    cursor, months, seconds = 0, 0, 0
    while cursor < len(value):
        match = _DURATION.match(value, cursor)
        if not match:
            return None
        raw, unit = match.groups()
        unit = unit if len(unit) <= 2 else unit.lower().removesuffix("s")
        amount = float(raw)
        if unit in _MONTHS:
            months += amount * _MONTHS[unit]
        elif unit in _SECONDS:
            seconds += amount * _SECONDS[unit]
        else:
            return None
        cursor = match.end()
    return Duration(months, seconds) if cursor else None


def datetime_for(value):
    return value if isinstance(value, datetime) else datetime(value.year, value.month, value.day)


def epoch(value):
    return datetime_for(value).timestamp()


def offset(value, duration):
    months = int(duration.months + (0.5 if duration.months >= 0 else -0.5))
    year, month = divmod(value.year * 12 + value.month - 1 + months, 12)
    day = min(value.day, monthrange(year, month + 1)[1])
    start = value.replace(year=year, month=month + 1, day=day)
    if isinstance(start, datetime) or duration.seconds % 86400:
        start = datetime_for(start)
        if duration.seconds:
            return datetime.fromtimestamp(epoch(start) + duration.seconds, tz=start.tzinfo)
        return start
    return start + timedelta(seconds=duration.seconds)


def _ordinal(number):
    return str(number) + ("th" if 11 <= number % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th"))


_LOCAL_FORMATS = {
    "LT": "h:mm A", "LTS": "h:mm:ss A", "L": "MM/DD/YYYY", "LL": "MMMM D, YYYY",
    "LLL": "MMMM D, YYYY h:mm A", "LLLL": "dddd, MMMM D, YYYY h:mm A",
    "l": "M/D/YYYY", "ll": "MMM D, YYYY", "lll": "MMM D, YYYY h:mm A", "llll": "ddd, MMM D, YYYY h:mm A",
}


def format_date(value, pattern):
    value = datetime_for(value)
    iso_year, iso_week, iso_day = value.isocalendar()
    sunday_day = iso_day % 7
    sunday_week = 1 + (value.timetuple().tm_yday + date(value.year, 1, 1).isoweekday() % 7 - 1) // 7
    sunday_year = value.year
    if sunday_week > 52 and value.timetuple().tm_yday + 6 - sunday_day > 365 + isleap(value.year):
        sunday_week, sunday_year = 1, value.year + 1
    day_of_year = value.timetuple().tm_yday
    hr = value.hour
    quarter = (value.month - 1) // 3 + 1
    zone = value.astimezone().strftime("%z") if value.tzinfo is None else value.strftime("%z")
    tokens = {
        "Y": value.year, "YY": f"{value.year % 100:02d}", "YYYY": f"{value.year:04d}",
        "YYYYY": f"{value.year:05d}", "YYYYYY": f"+{value.year:06d}",
        "Q": quarter, "Qo": _ordinal(quarter),
        "M": value.month, "Mo": _ordinal(value.month), "MM": value.strftime("%m"),
        "MMM": value.strftime("%b"), "MMMM": value.strftime("%B"),
        "D": value.day, "Do": _ordinal(value.day), "DD": value.strftime("%d"),
        "DDD": day_of_year, "DDDo": _ordinal(day_of_year), "DDDD": f"{day_of_year:03d}",
        "d": sunday_day, "do": _ordinal(sunday_day), "dd": value.strftime("%a")[:2],
        "ddd": value.strftime("%a"), "dddd": value.strftime("%A"), "e": sunday_day, "E": iso_day,
        "w": sunday_week, "wo": _ordinal(sunday_week), "ww": f"{sunday_week:02}",
        "W": iso_week, "Wo": _ordinal(iso_week), "WW": f"{iso_week:02}",
        "gg": f"{sunday_year % 100:02}", "gggg": f"{sunday_year:04}", "ggggg": f"{sunday_year:05}",
        "GG": f"{iso_year % 100:02}", "GGGG": f"{iso_year:04}", "GGGGG": f"{iso_year:05}",
        "H": hr, "HH": f"{hr:02d}", "h": hr % 12 or 12, "hh": f"{hr % 12 or 12:02d}",
        "k": hr or 24, "kk": f"{hr or 24:02d}", "a": "am" if hr < 12 else "pm",
        "A": "AM" if hr < 12 else "PM", "m": value.minute, "mm": value.strftime("%M"),
        "s": value.second, "ss": value.strftime("%S"), "Z": zone[:3] + ":" + zone[3:], "ZZ": zone,
        "X": int(epoch(value)), "x": int(epoch(value) * 1000),
        "z": value.tzname() or "", "zz": "Coordinated Universal Time" if value.tzinfo == timezone.utc else "",
    }
    fraction = f"{value.microsecond // 1000:03d}" + "000000"
    tokens.update({"S" * digits: fraction[:digits] for digits in range(1, 10)})
    for key in ("LTS", "LT", "LLLL", "LLL", "LL", "L", "llll", "lll", "ll", "l"):
        tokens[key] = re.sub("|".join(sorted(tokens, key=len, reverse=True)),
                             lambda match: str(tokens[match[0]]), _LOCAL_FORMATS[key])
    matcher = r"\[[^\]]*\]|\\.|" + "|".join(sorted(tokens, key=len, reverse=True))
    return re.sub(matcher, lambda match: (match[0][1:-1] if match[0].startswith("[") else
                                        match[0][1:] if match[0].startswith("\\") else str(tokens[match[0]])), pattern)


def relative_date(value, now):
    difference = epoch(value) - epoch(now)
    seconds = abs(difference)
    for limit, scale, unit in ((45, 1, "second"), (90, 60, "minute"), (2700, 60, "minute"),
                               (5400, 3600, "hour"), (79200, 3600, "hour"), (129600, 86400, "day"),
                               (2246400, 86400, "day"), (3888000, 2592000, "month"),
                               (27648000, 2592000, "month"), (47336400, 31557600, "year"),
                               (float("inf"), 31557600, "year")):
        if seconds < limit:
            amount = max(1, int(seconds / scale + .5))
            label = ("a few seconds" if unit == "second" else f"{amount} {unit}s" if amount > 1
                     else "an hour" if unit == "hour" else f"a {unit}")
            return f"in {label}" if difference > 0 else f"{label} ago"
    return None
