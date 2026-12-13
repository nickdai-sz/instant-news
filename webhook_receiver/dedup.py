"""Article identity and filtering for the local inbox's Markdown reports."""

import hashlib
import re
import sqlite3
import unicodedata
from html import unescape
from urllib.parse import parse_qsl, urlencode, urlsplit


ARTICLE_LINE = re.compile(
    r"^[ \t]*\d+\.[ \t]+(?:\[(?P<source>[^\]\n]+)\][ \t]+)?(?:🆕[ \t]+)?"
    r"\[(?P<title>.+?)\]\((?P<url>https?://[^\s]+)\)(?=\s|$)", re.IGNORECASE,
)
REPORT_HEADER = re.compile(r"^\*\*(?:总新闻|类型)：\*\*", re.MULTILINE)
REPORT_SECTION = re.compile(r"^(?:📊|📰|🆕|🔍|📋)\s+\*\*(.+?)\*\*\s+\(共 ")
REPORT_AI_PREFIX = "**✨ AI "
WEBSITE_SECTION = "网页采集"
TRACKING_PARAMS = {"fbclid", "gclid", "msclkid"}


def _title_key(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", unescape(title)).casefold()
    return "".join(char for char in normalized if char.isalnum())


def _url_key(url: str) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(unescape(url.strip()))
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return ""
        query = urlencode([
            (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMS
        ])
        fragment = parts.fragment if parts.fragment.startswith(("/", "!/")) else ""
        return parts._replace(netloc=parts.netloc.lower(), path=parts.path or "/", query=query, fragment=fragment).geturl()
    except ValueError:
        return ""


def _claim(db: sqlite3.Connection, title: str, url: str, fallback: str = "") -> bool:
    keys = [(kind, value) for kind, value in (("title", _title_key(title)), ("url", _url_key(url))) if value]
    if not keys:
        keys = [("message", hashlib.sha256(fallback.encode()).hexdigest())]
    inserted = db.executemany(
        "INSERT INTO article_keys (kind, value) VALUES (?, ?) ON CONFLICT DO NOTHING", keys,
    )
    return inserted.rowcount == len(keys)


def filter_delivery(
    db: sqlite3.Connection, title: str, content: str, url: str = "", *, url_identity: bool = False,
) -> tuple[str, int, int]:
    """Deduplicate in the caller's transaction using the delivery's identity policy."""
    if url:
        identity_title = "" if url_identity else title
        return (content, 1, 0) if _claim(db, identity_title, url, content) else ("", 0, 1)
    kept = []
    accepted = duplicates = 0
    skip_details = False
    website_section = False
    for line in content.splitlines(keepends=True):
        trimmed = line.lstrip()
        if heading := REPORT_SECTION.match(trimmed):
            website_section = heading[1] == WEBSITE_SECTION
            skip_details = False
        elif trimmed.startswith(REPORT_AI_PREFIX):
            website_section = False
            skip_details = False
        elif match := ARTICLE_LINE.match(line):
            identity_title = "" if website_section else match["title"]
            skip_details = not _claim(db, identity_title, match["url"])
            if skip_details:
                duplicates += 1
                continue
            accepted += 1
        elif skip_details and (line.startswith("     ") or not line.strip()):
            continue
        else:
            skip_details = False
        kept.append(line)

    if not (accepted or duplicates):
        identity_title = "" if REPORT_HEADER.search(content) else title
        if _claim(db, identity_title, "", content):
            return content, 1, 0
        return "", 0, 1
    if not accepted:
        return "", 0, duplicates
    if duplicates:
        return f"本批次去重后收录 {accepted} 条\n\n" + "".join(kept), accepted, duplicates
    return content, accepted, 0
