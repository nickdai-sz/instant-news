"""Read the listing snapshot and resolve the records it contains."""

import json
import re
from ipaddress import ip_address
from urllib.parse import urlsplit

from .archive_view import LISTING_SNAPSHOT
from .browser_policy import BrowserError, _normalize_host, _on_site, _public_address
from .publication_date import parse_publication_date
from .website import discover_article_urls


DOCUMENT_EXTENSION = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?|odt|ods|odp|rtf|csv)$", re.IGNORECASE)


def is_listing_document(url: str) -> bool:
    """Identify HTTP document links that may be recorded from a publication row."""
    target = _public_address(url)
    if not target or not DOCUMENT_EXTENSION.search(target.path):
        return False
    host = _normalize_host(target.hostname)
    try:
        return ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".localhost", ".local", ".internal", ".test", ".invalid"))


def read_listing_snapshot(read_page, host, selectors):
    arguments = ", ".join(json.dumps(value) for value in selectors)
    script = f"({LISTING_SNAPSHOT})({arguments})"
    page = read_page(host, script, detect_challenge=True)
    if page.get("article_scope_error"):
        raise BrowserError("发布列表选择器无效")
    if not isinstance(page.get("html"), str):
        raise BrowserError("无法读取渲染后的发布列表")
    return page


def page_records(page, origin, feed, *, preserve_route_fragment=False, partial_dates=None):
    rows = {}
    article_path = re.compile(feed.article_path) if feed.article_path else None
    document_hosts = {_normalize_host(host) for host in feed.listing_document_hosts}
    article_scope = page.get("article_scope")
    scoped = bool(page.get("articles_scoped"))
    for record in page.get("articles", ()):
        url = record["url"]
        raw_date = record.get("published", "")
        partial = article_scope == "semantic" and record.get("published_partial")
        # A custom strptime format can silently supply a default year for a partial date.
        published = "" if partial else raw_date
        if document_hosts:
            target = _public_address(url)
            if not target or target.hostname not in document_hosts or not target.path.lower().endswith(".pdf"):
                continue
        elif not _on_site(url, origin):
            if article_scope != "semantic" or not is_listing_document(url) or not parse_publication_date(
                published, feed.article_timezone, feed.article_date_format,
            ):
                if article_scope == "semantic":
                    scoped = False
                continue
        if article_path and not article_path.fullmatch(urlsplit(url).path):
            continue
        target, current = urlsplit(url), urlsplit(page["url"])
        if not preserve_route_fragment:
            target, current = target._replace(fragment=""), current._replace(fragment="")
        if target == current:
            continue
        title = record["title"].strip()
        if not title:
            continue
        if url not in rows:
            rows[url] = (title, published, bool(record.get("pinned")))
            if partial and partial_dates is not None:
                partial_dates[url] = raw_date
    explicit_path_or_scope = feed.article_path or feed.listing_scope_selector
    if not scoped and article_scope not in {"semantic", "ambiguous"} and not feed.listing_item_selector \
            and not document_hosts and (article_scope is None or explicit_path_or_scope):
        in_scope = {entry["href"] for entry in page.get("entries", ()) if entry.get("in_scope")}
        for url in discover_article_urls(page["html"], page["url"], feed.article_path):
            if not feed.listing_scope_selector or url in in_scope:
                rows.setdefault(url, ("", "", False))
    return rows, scoped
