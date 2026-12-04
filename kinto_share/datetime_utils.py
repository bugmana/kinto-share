"""Date and time range parsing in Europe/Stockholm timezone."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")
DEFAULT_START_TIME = time(9, 0)
DEFAULT_END_TIME = time(18, 0)


@dataclass(frozen=True)
class DateRange:
    """A validated timezone-aware start/end window."""

    start: datetime
    end: datetime

    @property
    def start_utc(self) -> datetime:
        return self.start.astimezone(timezone.utc)

    @property
    def end_utc(self) -> datetime:
        return self.end.astimezone(timezone.utc)

    @property
    def duration_hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0

    def format_local(self) -> str:
        s_local = self.start.astimezone(STOCKHOLM_TZ)
        e_local = self.end.astimezone(STOCKHOLM_TZ)
        tz_name = s_local.tzname() or "Europe/Stockholm"
        return f"{s_local.strftime('%Y-%m-%d %H:%M')} -> {e_local.strftime('%Y-%m-%d %H:%M')} ({tz_name})"


def parse_datetime(
    value: str,
    *,
    default_time: time | None = None,
    tz: ZoneInfo = STOCKHOLM_TZ,
) -> datetime:
    """Parse a date or datetime string into a timezone-aware datetime.

    Supported formats:
      - YYYY-MM-DD (uses `default_time`, raising ValueError if None)
      - YYYY-MM-DD HH:MM or YYYY-MM-DDTHH:MM
      - YYYY-MM-DD HH:MM:SS or full ISO-8601 (including Z or +HH:MM)
    """
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Empty date/time value.")

    # Date-only input (YYYY-MM-DD)
    if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
        try:
            parsed_date = date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid date {value!r}. Expected YYYY-MM-DD.") from exc
        if default_time is None:
            raise ValueError(f"Time is required for {value!r} (e.g. '{cleaned} 10:00').")
        return datetime.combine(parsed_date, default_time, tzinfo=tz)

    # ISO-8601 datetime (supports space separator and trailing Z in Python 3.11+)
    iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError as exc:
        raise ValueError(
            f"Invalid datetime {value!r}. Use 'YYYY-MM-DD', 'YYYY-MM-DD HH:MM', or ISO-8601."
        ) from exc

    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def parse_date_range(
    start_str: str,
    end_str: str | None = None,
    *,
    days: float | None = None,
    hours: float | None = None,
    tz: ZoneInfo = STOCKHOLM_TZ,
) -> DateRange:
    """Parse and validate a start/end date range or start + duration."""
    start_dt = parse_datetime(start_str, default_time=DEFAULT_START_TIME, tz=tz)

    has_duration = days is not None or hours is not None
    if end_str and has_duration:
        raise ValueError("Specify either --end or --days/--hours, not both.")
    if not end_str and not has_duration:
        raise ValueError("Specify --end or a duration (--days / --hours).")

    if end_str:
        end_dt = parse_datetime(end_str, default_time=DEFAULT_END_TIME, tz=tz)
    else:
        total_hours = (days or 0.0) * 24.0 + (hours or 0.0)
        if total_hours <= 0:
            raise ValueError("Duration (--days / --hours) must be greater than 0.")
        end_dt = start_dt + timedelta(hours=total_hours)

    if end_dt <= start_dt:
        raise ValueError(
            f"End time ({end_dt.isoformat()}) must be after start time ({start_dt.isoformat()})."
        )

    return DateRange(start=start_dt, end=end_dt)
