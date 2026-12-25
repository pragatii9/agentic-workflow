"""Time helpers.

Convention: every datetime stored in the database is *naive UTC*. Conversion to the user's
timezone happens only at the edges (parsing user-facing text, formatting, working-hours windows).
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def get_tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def to_local(dt: datetime, tzname: str | None) -> datetime:
    return dt.replace(tzinfo=UTC).astimezone(get_tz(tzname))


def to_utc_naive(dt: datetime, default_tz: str | None = "UTC") -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_tz(default_tz))
    return dt.astimezone(UTC).replace(tzinfo=None)


def local_to_utc(naive_local: datetime, tzname: str | None) -> datetime:
    return naive_local.replace(tzinfo=get_tz(tzname)).astimezone(UTC).replace(tzinfo=None)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") + "Z" if dt else None


def parse_iso(value: str | None, default_tz: str | None = "UTC") -> datetime | None:
    """Parse an ISO string (with Z / offset / none) into naive UTC. Naive input is read in default_tz."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return to_utc_naive(dt, default_tz)


def human_delta(seconds: float) -> str:
    s = abs(int(seconds))
    if s < 90:
        return "1m"
    if s < 3600 * 2:
        return f"{round(s / 60)}m"
    if s < 3600 * 48:
        return f"{round(s / 3600)}h"
    return f"{round(s / 86400)}d"


def round_up(dt: datetime, minutes: int = 5) -> datetime:
    dt = dt.replace(second=0, microsecond=0)
    extra = (-dt.minute) % minutes
    return dt + timedelta(minutes=extra)


def fmt_when(dt: datetime, tzname: str | None, now: datetime | None = None) -> str:
    """'today 17:00', 'tomorrow 10:00', 'Fri 17:00', '30 Dec 17:00'."""
    now = now or utcnow()
    l, n = to_local(dt, tzname), to_local(now, tzname)
    days = (l.date() - n.date()).days
    clock = l.strftime("%H:%M")
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"tomorrow {clock}"
    if days == -1:
        return f"yesterday {clock}"
    if 1 < days < 7:
        return f"{l.strftime('%a')} {clock}"
    return f"{l.day} {l.strftime('%b')} {clock}"
