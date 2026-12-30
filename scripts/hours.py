"""Kleine, strenge Teilmenge deutscher Zeitangaben und von opening_hours."""
import re
from datetime import date, datetime, timedelta
from functools import lru_cache

from .tariffs import BERLIN, clock, duration

DE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
OSM = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
DAY = "(?:" + "|".join(DE) + ")"
RANGE = rf"{DAY}(?:\s*[-–]\s*{DAY})?"
DAYS = rf"{RANGE}(?:\s*(?:\+|,)\s*{RANGE})*"
TIME = r"\d{1,2}(?:[:.]\d\d)?"
SPAN = rf"{TIME}\s*(?:-|–|bis)\s*{TIME}"
RULE = re.compile(rf"({DAYS})\s*:?\s*({SPAN}(?:\s+{SPAN})*)")


def _days(expression, tokens):
    selected = set()
    for part in re.split(r"\s*[+,]\s*", expression):
        first, *rest = re.split(r"\s*[-–]\s*", part)
        i = tokens.index(first)
        j = tokens.index(rest[0]) if rest else i
        selected.update(x % 7 for x in range(i, j + 1 if j >= i else j + 8))
    return selected


def _clock(value, end=False):
    hour, _, minutes = value.replace(".", ":").partition(":")
    formatted = f"{int(hour):02d}:{minutes or '00'}"
    if end and formatted in ("00:00", "24:00"):
        return "24:00"
    clock(formatted)
    return formatted


def de_hours(text):
    """Übernimmt nur vollständig verstandene Angaben. Werktage schließen Feiertage aus."""
    if not text:
        return None
    text = text.strip().replace("_", " ").replace("/", ";")
    text = re.sub(r"\b(?:von|Uhr)\b|(?<=\d)h\b", "", text, flags=re.I)
    text = re.sub(r"(?<=\b(?:Mo|Di|Mi|Do|Fr|Sa|So))\.", "", text)
    ph_off = bool(re.search(r"\b(?:werktags|PH\s+off)\b", text, re.I))
    text = re.sub(r"\bPH\s+off\b", "", text, flags=re.I)
    text = re.sub(r"\bwerktags\b", "Mo-Sa", text, flags=re.I)
    text = re.sub(r"\btäglich\b", "Mo-So", text, flags=re.I)
    text = re.sub(r"\b(?!Mo|Di|Mi|Do|Fr|Sa|So)(Tu|We|Th|Su)\b", lambda m: DE[OSM.index(m[0])], text)
    text = text.strip(" ;")
    rules, cursor = [], 0
    try:
        for match in RULE.finditer(text):
            if text[cursor:match.start()].strip(" ,;+"):
                return None
            cursor = match.end()
            days = sorted(_days(match[1], DE))
            labels = [OSM[i] for i in days]
            if len(days) > 2 and days[-1] - days[0] == len(days) - 1:
                labels = [labels[0] + "-" + labels[-1]]
            spans = []
            for part in re.findall(SPAN, match[2]):
                a, b = re.split(r"\s*(?:-|–|bis)\s*", part)
                a, b = _clock(a), _clock(b, end=True)
                if a == b:
                    return None
                spans.append(a + "-" + b)
            rules.append(",".join(labels) + " " + ",".join(spans))
    except ValueError:
        return None
    if not rules or text[cursor:].strip(" ,;"):
        return None
    return "; ".join(rules) + ("; PH off" if ph_off else "")


def _week_intervals(spec):
    """Eindeutige, tageweise OSM-Zeitfenster als Minuten ab Montag 00:00."""
    intervals = []
    for part in spec.split(";"):
        selector, _, times = part.strip().partition(" ")
        if not times and selector[:1].isdigit():
            selector, times = "Mo-Su", selector
        days = _days(selector, OSM)
        for span in (times or "00:00-24:00").split(","):
            if not re.fullmatch(r"\d\d:\d\d-\d\d:\d\d", span):
                raise ValueError("Unbekanntes Wochenfenster")
            start, end = span.split("-")
            left = clock(start)
            right = clock(end) if end != "24:00" else None
            a = left.hour * 60 + left.minute
            b = right.hour * 60 + right.minute if right else 1440
            if b <= a:
                raise ValueError("Leeres oder mehrdeutiges Wochenfenster")
            for day in days:
                intervals.append((day * 1440 + a, day * 1440 + b))
    return intervals


@lru_cache(maxsize=256)
def complementary_hours(paid, free):
    """Die beiden Zeitpläne müssen zusammen genau eine Woche ergeben, ohne Lücken oder Überschneidungen."""
    try:
        spans = sorted(_week_intervals(paid) + _week_intervals(free))
    except ValueError:
        return False
    end = 0
    for begin, next_end in spans:
        if begin != end:
            return False
        end = next_end
    return end == 7 * 1440


def _easter(year):
    """Gregorianischer Ostersonntag nach Meeus/Jones/Butcher."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    h = (19 * a + b - d - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def holiday(day, mask, *, certain=False):
    """True bei belegtem Feiertag. Unklare Grenze oder lokale Ausnahme bleibt offen."""
    if (day.month, day.day) in {(1, 1), (5, 1), (10, 3), (12, 25), (12, 26)}:
        return True
    delta = (day - _easter(day.year)).days
    if delta in (-2, 1, 39, 50):
        return True
    flags = {(1, 6): 1, (3, 8): 2, (8, 15): 8, (9, 20): 16, (10, 31): 32, (11, 1): 64}
    flag = flags.get((day.month, day.day), 0)
    if delta == 60:
        flag = 4
    if day.month == 11 and 16 <= day.day <= 22 and day.weekday() == 2:
        flag = 128
    if flag and mask & flag:
        return True
    if flag in (4, 8) or (day.month, day.day) == (8, 8):
        return None
    return False if certain else None


def covers(spec, start, end, *, public_holiday=None):
    """Der gesamte Aufenthalt muss in einem belegten Fenster liegen."""
    if duration(start, end) <= 0:
        return False
    start, end = start.astimezone(BERLIN), end.astimezone(BERLIN)
    if spec == "24/7":
        return True
    parts = spec.split("; ")
    if "PH off" in parts:
        if public_holiday is not False or start.date() != end.date():
            return False
        parts.remove("PH off")
    for rule in parts:
        days, times = rule.split(" ")
        selected = _days(days, OSM)
        for span in times.split(","):
            a, b = span.split("-")
            first = clock(a)
            last = clock(b) if b != "24:00" else clock("00:00")
            for day in (start.date() - timedelta(days=1), start.date()):
                if day.weekday() not in selected:
                    continue
                left = datetime.combine(day, first, BERLIN)
                right = datetime.combine(day + timedelta(days=last <= first), last, BERLIN)
                if left <= start < right and end <= right:
                    return True
    return False
