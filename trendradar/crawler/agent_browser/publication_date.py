"""Normalize publication dates and distinguish dates from timestamps."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo


CHINESE_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s+(\d{1,2}:\d{2}(?::\d{2})?))?")
YMD_DATE_RE = re.compile(
    r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"
    r"(?:(?:[\sT]+|-)(\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:?\d{2})?)?",
    re.IGNORECASE,
)


def _pad_clock(clock: str) -> str:
    return f"0{clock}" if len(clock) >= 2 and clock[1] == ":" else clock


def parse_publication_date(raw: object, article_timezone: str = "", article_date_format: str = "") -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.replace("\xa0", " ").strip()
    if not text:
        return None

    normalized = None
    has_time = False
    if match := CHINESE_DATE_RE.fullmatch(text):
        year, month, day, clock = match.groups()
        has_time = bool(clock)
        normalized = f"{year}-{int(month):02d}-{int(day):02d}" + (f"T{_pad_clock(clock)}" if clock else "")
    elif match := YMD_DATE_RE.fullmatch(text):
        year, month, day, clock, offset = match.groups()
        has_time = bool(clock)
        tz_suffix = "+00:00" if offset and offset.upper() == "Z" else (offset or "")
        normalized = f"{year}-{int(month):02d}-{int(day):02d}" + (f"T{_pad_clock(clock)}{tz_suffix}" if clock else "")

    if normalized is not None:
        try:
            published = datetime.fromisoformat(normalized)
        except ValueError:
            return None
        if has_time and published.tzinfo is None and article_timezone:
            published = published.replace(tzinfo=ZoneInfo(article_timezone))
        return published.isoformat() if has_time else published.date().isoformat()

    if not article_date_format:
        return None
    try:
        published = datetime.strptime(text, article_date_format)
    except ValueError:
        return None
    includes_time = any(part in article_date_format for part in ("%H", "%I", "%X", "%z"))
    if includes_time and published.tzinfo is None and article_timezone:
        published = published.replace(tzinfo=ZoneInfo(article_timezone))
    return published.isoformat() if includes_time else published.date().isoformat()
