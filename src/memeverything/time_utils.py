from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone


def local_tz():
    return datetime.now().astimezone().tzinfo or timezone.utc


def now_iso() -> str:
    return datetime.now(local_tz()).isoformat(timespec="seconds")


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    s = value.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=local_tz())
        return dt.astimezone(local_tz())
    except ValueError:
        return None


def resolve_time_bound(value: str | None, *, is_end: bool = False) -> str | None:
    """Resolve calendar/relative/ISO time specs into local ISO-8601 strings.

    Supported inputs:
      - 'today', 'yesterday', 'this_week'
      - relative offsets: '1h', '24h', '7d', '30m'
      - date: 'YYYY-MM-DD'
      - datetime: 'YYYY-MM-DD HH:MM[:SS]' or full ISO-8601
    """
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    low = raw.lower()
    tz = local_tz()
    now = datetime.now(tz)

    if low == "now":
        return now.isoformat(timespec="seconds")
    if low == "today":
        dt = now.replace(hour=23, minute=59, second=59, microsecond=0) if is_end else now.replace(hour=0, minute=0, second=0, microsecond=0)
        return dt.isoformat(timespec="seconds")
    if low == "yesterday":
        y = now - timedelta(days=1)
        dt = y.replace(hour=23, minute=59, second=59, microsecond=0) if is_end else y.replace(hour=0, minute=0, second=0, microsecond=0)
        return dt.isoformat(timespec="seconds")
    if low in ("this_week", "week"):
        monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        dt = now if is_end else monday
        return dt.isoformat(timespec="seconds")

    m = re.fullmatch(r"(\d+)\s*([mhdw])", low)
    if m:
        amount = int(m.group(1))
        unit = m.group(2)
        delta = {
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
            "w": timedelta(weeks=amount),
        }[unit]
        return (now - delta).isoformat(timespec="seconds")

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        base = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=tz)
        if is_end:
            base = base.replace(hour=23, minute=59, second=59)
        return base.isoformat(timespec="seconds")

    dt = parse_timestamp(raw)
    if dt is not None:
        return dt.isoformat(timespec="seconds")

    return raw
