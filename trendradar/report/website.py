"""Group website results by channel for display without relevance filtering."""

from datetime import datetime
from zoneinfo import ZoneInfo

from trendradar.utils.time import format_iso_time_friendly


def website_report_items(items: list[dict], new_items: list[dict], timezone: str) -> list[dict]:
    zone = ZoneInfo(timezone)

    def publication_time(item: dict) -> float:
        try:
            published = datetime.fromisoformat(item["published_at"])
        except (TypeError, ValueError):
            return float("-inf")
        return (published if published.tzinfo else published.replace(tzinfo=zone)).timestamp()

    new_keys = {(item["feed_id"], item["url"]) for item in new_items}
    groups = {}
    for item in sorted(items, key=publication_time, reverse=True):
        source = item["feed_name"]
        group = groups.setdefault(item["feed_id"], {"word": source, "count": 0, "titles": []})
        group["titles"].append({
            "title": item["title"],
            "source_name": source,
            "url": item["url"],
            "mobile_url": "",
            "published_at": item["published_at"],
            "time_display": format_iso_time_friendly(item["published_at"], timezone),
            "author": item["author"],
            "summary": item["summary"],
            "is_new": (item["feed_id"], item["url"]) in new_keys,
            "count": 1,
            "ranks": [],
            "rank_threshold": 0,
        })
        group["count"] += 1
    return list(groups.values())


def with_website_region(region_order: list[str]) -> list[str]:
    """Place the website region in reports configured before it was introduced."""
    if "website" in region_order:
        return region_order
    region_order = list(region_order)
    position = region_order.index("rss") + 1 if "rss" in region_order else len(region_order)
    region_order.insert(position, "website")
    return region_order
