"""Identify the acquisition method for each article in a delivered report."""

import re
from pathlib import Path

from .dedup import ARTICLE_LINE, REPORT_AI_PREFIX, REPORT_SECTION, WEBSITE_SECTION


ACQUISITION_METHODS = {"rss", "website", "search", "hotlist"}
SECTION_METHODS = {
    "RSS 订阅统计": "rss",
    "RSS 本次新增": "rss",
    WEBSITE_SECTION: "website",
    "联网搜索结果": "search",
    "联网搜索本次新增": "search",
    "热点词汇统计": "hotlist",
    "热点新闻统计": "hotlist",
    "本次新增热点新闻": "hotlist",
    "独立展示区": "unknown",
}
SOURCE_GROUP = re.compile(r"^\*\*(.+?)\*\*\s+\(\d+ 条\):\s*$")


def channel_methods(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    try:
        from trendradar.channels import load_channels

        methods = {}
        for channel in load_channels(path):
            name, method = channel["name"].strip(), channel["kind"]
            if method in ACQUISITION_METHODS:
                methods[name] = method if methods.get(name, method) == method else "unknown"
        return methods
    except (ImportError, OSError, ValueError):
        return {}


def article_badges(content: str, methods: dict[str, str], explicit: str = "") -> list[dict]:
    """Annotate visible lines, which already have duplicate articles removed."""
    badges = []
    section = "unknown"
    source = ""
    for index, line in enumerate(content.split("\n")):
        line = line.strip()
        if heading := REPORT_SECTION.match(line):
            section = SECTION_METHODS.get(heading[1], "unknown")
            source = ""
        elif line.startswith(REPORT_AI_PREFIX):
            section = "analysis"
        elif group := SOURCE_GROUP.match(line):
            source = group[1]
        elif section != "analysis" and (article := ARTICLE_LINE.match(line)):
            named_method = methods.get((article["source"] or source).strip())
            if section in {"website", "search", "hotlist"}:
                method = section
            elif section == "rss":
                method = named_method if named_method in {"rss", "website", "unknown"} else explicit or "rss"
            else:
                method = named_method or explicit or "unknown"
            badges.append({"line": index, "method": method})
    if not badges and explicit:
        badges.append({"line": None, "method": explicit})
    return badges
