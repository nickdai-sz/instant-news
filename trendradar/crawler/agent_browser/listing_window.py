"""Filter and establish time coverage from article dates in listing order."""

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Iterable, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pytz.exceptions import InvalidTimeError

from trendradar.core.publication_window import PublicationWindow


Position = Literal["before", "inside", "after", "uncertain"]


def _utc(stamp: datetime, zone: tzinfo) -> datetime:
    if stamp.tzinfo is not None:
        return stamp.astimezone(timezone.utc)
    if hasattr(zone, "localize"):
        # pytz requires localize for naive datetimes. Its exceptions are caught
        # by _bounds, since ambiguous local times do not establish coverage.
        return zone.localize(stamp, is_dst=None).astimezone(timezone.utc)

    candidates = set()
    for fold in (0, 1):
        instant = stamp.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if instant.astimezone(zone).replace(tzinfo=None) == stamp:
            candidates.add(instant)
    if len(candidates) != 1:
        raise ValueError("publication time has no unique timezone mapping")
    return candidates.pop()


def _bounds(
    value: str,
    window: PublicationWindow | None,
    source_timezone: str,
) -> tuple[datetime, tuple[datetime, bool]] | None:
    if not isinstance(value, str) or not (text := value.strip()):
        return None
    try:
        zone = window.zone if window is not None else timezone.utc
        if source_timezone:
            zone = ZoneInfo(source_timezone)
        if len(text) == 10:
            day = date.fromisoformat(text)
            first = _utc(datetime.combine(day, time.min), zone)
            following = _utc(datetime.combine(day + timedelta(days=1), time.min), zone)
            return first, (following, False)

        stamp = _utc(datetime.fromisoformat(text), zone)
        return stamp, (stamp, True)
    except (ValueError, OverflowError, ZoneInfoNotFoundError, InvalidTimeError):
        return None


def _before(ceiling: tuple[datetime, bool], start: datetime) -> bool:
    # The window is inclusive, while the following midnight of a date-only
    # value is exclusive. A precise timestamp equal to start is in the window.
    return ceiling < (start, True)


def publication_position(
    published_at: str,
    window: PublicationWindow | None,
    source_timezone: str = "",
) -> Position:
    """Classify a timestamp or source-local day against an inclusive window."""
    bounds = _bounds(published_at, window, source_timezone)
    if bounds is None:
        return "uncertain"
    if window is None:
        return "inside"

    if window.date_only_by_calendar and len(published_at.strip()) == 10:
        day = date.fromisoformat(published_at.strip())
        if day < window.search_date:
            return "before"
        if day > window.end.astimezone(window.zone).date():
            return "after"
        return "inside"

    earliest, ceiling = bounds
    if _before(ceiling, window.start):
        return "before"
    if earliest > window.end:
        return "after"
    if earliest >= window.start and ceiling[0] <= window.end:
        return "inside"
    return "uncertain"


class ListingCoverage:
    """Track publication order using the dates of new, regular listing rows."""

    def __init__(
        self, window: PublicationWindow | None, source_timezone: str, newest_first: bool, *, infer_order=False,
    ):
        self.window = window
        self.source_timezone = source_timezone
        self._declared = newest_first
        self._infer_order = infer_order
        self._valid = True
        self._ceiling: tuple[datetime, bool] | None = None
        self._previous_page_tail: datetime | None = None
        self._across_pages = False

    def observe(self, records: Iterable[str], *, scoped: bool, declared: bool = False) -> str:
        """Return a stop reason once a descending listing crosses the inclusive cutoff."""
        if not scoped:
            self._valid = False
        self._declared |= declared
        if self.window is None or not self._valid or not (self._declared or self._infer_order):
            return ""

        tail = None
        older = 0
        size = 0
        for published_at in records:
            bounds = _bounds(published_at, self.window, self.source_timezone)
            if bounds is None:
                self._valid = False
                return ""
            earliest, ceiling = bounds
            if self.window.date_only_by_calendar:
                # A later document on the cutoff day can still qualify even
                # when the current row has a clock time before the cutoff.
                latest = ceiling[0] if ceiling[1] else ceiling[0] - timedelta(microseconds=1)
                older += latest.astimezone(self.window.zone).date() < self.window.search_date
            else:
                older += _before(ceiling, self.window.start)
            if self._ceiling is not None:
                if (earliest, True) > self._ceiling:
                    self._valid = False
                    return ""
                self._ceiling = min(self._ceiling, ceiling)
            else:
                self._ceiling = ceiling
            tail = bounds
            size += 1

        if self._declared and older:
            return "window_covered"
        if not self._infer_order or size < 2 or tail is None:
            return ""
        earliest, ceiling = tail
        if self._previous_page_tail is not None and _before(ceiling, self._previous_page_tail):
            self._across_pages = True
        self._previous_page_tail = earliest
        if self._across_pages and older == size:
            return "window_covered_inferred"
        return ""
