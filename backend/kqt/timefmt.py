"""Display times in US Eastern (America/New_York; EST/EDT handled automatically). Internal logic stays in UTC."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def et_dt(ts: float | datetime) -> datetime:
    if isinstance(ts, datetime):
        return (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(ET)
    return datetime.fromtimestamp(ts, ET)


def et_time(ts: float | datetime, seconds: bool = False) -> str:
    """'9:05 PM ET' (or '9:05:07 PM ET')."""
    d = et_dt(ts)
    return d.strftime("%-I:%M:%S %p ET" if seconds else "%-I:%M %p ET")


def et_hm(ts: float | datetime) -> str:
    """Short 24-h clock for compact lists: '21:05'."""
    return et_dt(ts).strftime("%H:%M")


def et_date(ts: float | datetime) -> str:
    return et_dt(ts).strftime("%Y-%m-%d")


def utc_reset_et() -> str:
    """When the UTC-day paper loss window resets, in Eastern ('7:00 PM ET' in winter, '8:00 PM ET' in summer)."""
    now = datetime.now(timezone.utc)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return et_time(nxt)
