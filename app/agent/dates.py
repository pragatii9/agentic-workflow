"""Natural-language date/time parsing for the rules-based extractor.

Relative expressions ("tomorrow", "by Friday 5pm", "at 12") are resolved against `ref`, the moment the
message was *received*, not the moment we process it. That keeps "due Friday" in a 3-day-old email correct.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

_MONTH_RE = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_WD_LONG = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
_WD_SHORT = {"mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3, "fri": 4, "sat": 5, "sun": 6}


@dataclass
class When:
    when: datetime | None  # tz-aware, in the same zone as `ref`
    explicit_time: bool = False
    explicit_day: bool = False
    text: str = ""
    pos: int = -1  # character offset of the earliest date/time expression in the text


def _mk_clock(h: int, m: int, ampm: str | None) -> time | None:
    if ampm:
        a = ampm.lower()[0]
        if not 1 <= h <= 12:
            return None
        if a == "a":
            h = 0 if h == 12 else h
        else:
            h = 12 if h == 12 else h + 12
    elif m == 0 and 1 <= h <= 7:  # bare "at 3" in a work context means 3pm
        h += 12
    if not (0 <= h < 24 and 0 <= m < 60):
        return None
    return time(h, m)


_MONTH_WORDS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
_BARE_HOUR = re.compile(
    r"\b(?:at|by|before|around|@)\s+(\d{1,2})\b(?!\s*(?:[:/\-.]\d|st\b|nd\b|rd\b|th\b|" + _MONTH_WORDS +
    r"|people|items|slots|references|users|pm|am))"
)


def _find_clock(t: str) -> tuple[int, time] | None:
    """Return (position, clock) for the earliest clock expression."""
    found: list[tuple[int, time]] = []
    for m in re.finditer(r"(?<![\d:.])(\d{1,2}):(\d{2})\s*(am|pm|a\.m\.|p\.m\.)?", t):
        c = _mk_clock(int(m[1]), int(m[2]), m[3])
        if c:
            found.append((m.start(), c))
    for m in re.finditer(r"(?<![\d:.])(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])", t):
        c = _mk_clock(int(m[1]), 0, m[2])
        if c:
            found.append((m.start(), c))
    for m in _BARE_HOUR.finditer(t):
        c = _mk_clock(int(m[1]), 0, None)
        if c:
            found.append((m.start(), c))
    for m in re.finditer(r"\bnoon\b", t):
        found.append((m.start(), time(12, 0)))
    for m in re.finditer(r"\b(eod|end of (?:the )?day|cob|close of business)\b", t):
        found.append((m.start(), time(17, 0)))
    if found:
        return min(found, key=lambda x: x[0])
    for word, clock in (("tonight", time(20, 0)), ("this evening", time(18, 0)), ("this afternoon", time(15, 0)), ("this morning", time(9, 0))):
        m = re.search(r"(?<!since\s)(?<!from\s)(?<!earlier\s)(?<!all\s)" + word, t)
        if m:
            return m.start(), clock
    return None


def _find_day(t: str, ref: datetime) -> tuple[int, date] | None:
    today = ref.date()
    found: list[tuple[int, date]] = []

    for m in re.finditer(r"\bday after tomorrow\b", t):
        found.append((m.start(), today + timedelta(days=2)))
    for m in re.finditer(r"\b(tomorrow|tmrw|tmr)\b", t):
        found.append((m.start(), today + timedelta(days=1)))
    for m in re.finditer(r"\b(today|tonight|(?<!since\s)(?<!from\s)(?<!earlier\s)(?<!all\s)this (?:morning|afternoon|evening)|eod|end of (?:the )?day|cob)\b", t):
        found.append((m.start(), today))
    for m in re.finditer(r"\b(eow|end of (?:the )?week)\b", t):
        found.append((m.start(), today + timedelta(days=(4 - today.weekday()) % 7)))

    for m in re.finditer(r"\b(?:(next|this)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", t):
        wd = _WD_LONG[m[2]]
        delta = (wd - today.weekday()) % 7
        if m[1] == "next" and delta == 0:
            delta = 7
        found.append((m.start(), today + timedelta(days=delta)))
    for m in re.finditer(r"\b(next|this|on|by|before|till|until)\s+(mon|tues|tue|wed|thurs|thur|thu|fri|sat|sun)\b", t):
        wd = _WD_SHORT[m[2]]
        delta = (wd - today.weekday()) % 7
        if m[1] == "next" and delta == 0:
            delta = 7
        found.append((m.start(), today + timedelta(days=delta)))

    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", t):
        try:
            found.append((m.start(), date(int(m[1]), int(m[2]), int(m[3]))))
        except ValueError:
            pass
    for m in re.finditer(r"\b" + _MONTH_RE + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\s*:)", t):
        d = _safe_date(today, _MONTHS[m[1][:3]], int(m[2]))
        if d:
            found.append((m.start(), d))
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH_RE + r"\b", t):
        d = _safe_date(today, _MONTHS[m[2][:3]], int(m[1]))
        if d:
            found.append((m.start(), d))

    if not found:
        return None
    return min(found, key=lambda x: x[0])


def _safe_date(today: date, month: int, day: int) -> date | None:
    try:
        d = date(today.year, month, day)
    except ValueError:
        return None
    if d < today - timedelta(days=1):
        try:
            d = date(today.year + 1, month, day)
        except ValueError:
            return None
    return d


def parse_when(text: str, ref: datetime, default_time: time = time(17, 0)) -> When:
    """Find the first date/time mentioned in `text`, relative to `ref` (tz-aware)."""
    t = text.lower()

    m = re.search(r"\bin\s+(\d+|an?|half an)\s*(minutes?|mins?|hours?|hrs?|days?|weeks?)\b", t)
    if m:
        g = m[1]
        n = 0.5 if g.startswith("half") else 1 if g in ("a", "an") else int(g)
        unit = m[2][0]
        if unit in "mh":
            delta = timedelta(minutes=n) if unit == "m" else timedelta(hours=n)
            return When(ref + delta, True, True, m[0], m.start())
        days = n * (7 if unit == "w" else 1)
        d = ref.date() + timedelta(days=int(days))
        return When(datetime.combine(d, default_time, tzinfo=ref.tzinfo), False, True, m[0], m.start())

    clock = _find_clock(t)
    day = _find_day(t, ref)
    if clock is None and day is None:
        return When(None)

    if day is None:
        dt = datetime.combine(ref.date(), clock[1], tzinfo=ref.tzinfo)
        if dt < ref - timedelta(minutes=5):
            dt += timedelta(days=1)
        return When(dt, True, False, t[clock[0]:clock[0] + 12].strip(), clock[0])

    c = clock[1] if clock else default_time
    dt = datetime.combine(day[1], c, tzinfo=ref.tzinfo)
    pos = min(day[0], clock[0]) if clock else day[0]
    return When(dt, clock is not None, True, t[day[0]:day[0] + 14].strip(), pos)
