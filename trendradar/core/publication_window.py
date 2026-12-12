"""Publication time window shared by the collection channels."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo

import pytz


DEFAULT_LOOKBACK_DAYS = 1


def validate_lookback_days(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 2**53 - 1:
        raise ValueError("文章时效须为正整数天数")
    return value


@dataclass(frozen=True)
class PublicationWindow:
    start: datetime
    end: datetime
    zone: tzinfo
    date_only_by_calendar: bool = False

    @classmethod
    def recent(cls, days: int, now: datetime) -> "PublicationWindow":
        days = validate_lookback_days(days)
        end = now.astimezone(timezone.utc)
        earliest = datetime.min.replace(tzinfo=timezone.utc)
        start = end - timedelta(days=days) if days <= (end - earliest).days else earliest
        return cls(start, end, now.tzinfo)

    @property
    def search_date(self) -> date:
        try:
            return self.start.astimezone(self.zone).date()
        except OverflowError:
            return self.start.date()

    def includes(self, published_at: str | None, source_timezone: str = "") -> bool:
        return self.accepted_at(published_at, source_timezone) is not None

    def accepted_at(self, published_at: str | None, source_timezone: str = "") -> datetime | None:
        if not published_at:
            return None
        try:
            # For a date without a clock time, use the earliest possible time on that date.
            stamp = datetime.fromisoformat(published_at.strip())
            if stamp.tzinfo is None:
                zone = pytz.timezone(source_timezone) if source_timezone else self.zone
                stamp = zone.localize(stamp, is_dst=None) if hasattr(zone, "localize") else stamp.replace(tzinfo=zone)
            stamp = stamp.astimezone(timezone.utc)
            return stamp if self.start <= stamp <= self.end else None
        except (ValueError, OverflowError, pytz.InvalidTimeError, pytz.UnknownTimeZoneError):
            return None
