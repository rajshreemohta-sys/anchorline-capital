"""Time helpers. Everything is stored as UTC ISO-8601 text so SQLite and Postgres behave alike.

`now()` is the single clock the app uses, so tests can freeze it.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")

_override = None  # tests set this to a callable returning an aware datetime


def now() -> datetime:
    if _override is not None:
        return _override()
    return datetime.now(UTC)


def set_clock(fn) -> None:
    global _override
    _override = fn


def iso(dt: datetime | None = None) -> str:
    dt = dt or now()
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def parse(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def et(dt: datetime | None = None) -> datetime:
    return (dt or now()).astimezone(NY)


def ist(dt: datetime | None = None) -> datetime:
    return (dt or now()).astimezone(IST)


def today_et() -> date:
    return et().date()


def bucket_5min(dt: datetime | None = None) -> str:
    dt = (dt or now()).astimezone(UTC)
    dt = dt.replace(minute=dt.minute - dt.minute % 5, second=0, microsecond=0)
    return dt.isoformat(timespec="minutes")


def fmt_ist(s: str | None) -> str:
    dt = parse(s)
    if not dt:
        return "never"
    return dt.astimezone(IST).strftime("%-d %b %H:%M IST")


def fmt_et(s: str | None) -> str:
    dt = parse(s)
    if not dt:
        return "never"
    return dt.astimezone(NY).strftime("%-d %b %H:%M ET")


def age_seconds(s: str | None) -> float | None:
    dt = parse(s)
    if not dt:
        return None
    return (now() - dt).total_seconds()


def ago(s: str | None) -> str:
    a = age_seconds(s)
    if a is None:
        return "never"
    a = int(a)
    if a < 90:
        return f"{a}s ago"
    if a < 5400:
        return f"{a // 60}m ago"
    if a < 172800:
        return f"{a // 3600}h ago"
    return f"{a // 86400}d ago"


def minus(seconds: float) -> str:
    return iso(now() - timedelta(seconds=seconds))
