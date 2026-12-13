"""Collect from a publication listing using a supplied Crawl4AI browser session."""

from dataclasses import dataclass, replace
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from trendradar.core.collection_progress import report_task
from trendradar.core.visit_budget import VisitLimitReached

from ..article import ParsedArticle
from .browser_policy import BrowserError, RestrictedPage, _on_site
from .extraction import extract_detail_article, extract_listing_records, is_listing_document
from .listing_window import ListingCoverage, publication_position
from .pagination import _advance, pagination_end_confirmed, resolve_next_page
from .publication_date import parse_publication_date


LISTING_RETRY_DELAYS = (1, 2)
DEFAULT_CHANNEL_TIMEOUT = 300


class ChannelTimeLimitReached(Exception):
    """Raised when a single channel exceeds its hard wall-clock budget."""


@dataclass
class ListingStatus:
    error: str | None = None
    pages: int = 0
    links: int = 0
    exhausted: bool = False
    stop_reason: str = ""


class WebsiteCollector:
    """Coordinate listing, pagination and detail reads on top of Crawl4AI."""

    def __init__(
        self, browser, *, default_timezone="", channel_timeout=DEFAULT_CHANNEL_TIMEOUT,
        pagination_decider=None, listing_decider=None, detail_decider=None,
    ):
        self.browser = browser
        self.default_timezone = default_timezone
        self.channel_timeout = channel_timeout
        self.pagination_decider = pagination_decider
        self.listing_decider = listing_decider
        self.detail_decider = detail_decider
        self.status = ListingStatus()

    def _check_deadline(self, deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            minutes = int(round(self.channel_timeout / 60)) if self.channel_timeout else 5
            raise ChannelTimeLimitReached(f"达到单渠道采集时间上限（{minutes} 分钟）")

    def _detail_article(self, detail_browser, origin, url, feed, source_zone, *,
                        listing_title="", published_at=""):
        page = detail_browser._open_page(url, include_controls=False)
        final = page["url"]
        if not _on_site(final, origin):
            raise RestrictedPage("文章详情跳转至其他站点")
        decider = (lambda p: self.detail_decider(detail_browser, p)) if self.detail_decider else None
        return extract_detail_article(
            page, final, feed, source_zone,
            listing_title=listing_title, published_at=published_at,
            detail_decider=decider,
        )

    def fetch(self, feed, *, window=None):
        self.status = ListingStatus()
        deadline = (time.monotonic() + self.channel_timeout) if self.channel_timeout and self.channel_timeout > 0 else None
        if hasattr(self.browser, "_deadline"):
            self.browser._deadline = deadline
        page = self.browser._open_page(feed.url, include_controls=True)
        origin = urlsplit(page["url"])
        source_zone = feed.article_timezone or self.default_timezone
        document_window = window
        if window is not None:
            document_window = replace(
                window, zone=ZoneInfo(source_zone) if source_zone else window.zone, date_only_by_calendar=True,
            )
        coverage = ListingCoverage(
            document_window, source_zone, feed.listing_newest_first,
            infer_order=feed.infer_listing_order,
        )
        regular_urls = set()
        seen = {}
        articles = {}
        pending_content = set()
        unresolved = set()
        details_read = 0
        limit = max(feed.max_items, 0)
        if window is None and not feed.automatic_listing:
            limit = limit or 10
        detail_browser = None

        try:
            while True:
                try:
                    rows = {}
                    scoped = False
                    fresh = False
                    for attempt in range(len(LISTING_RETRY_DELAYS) + 1):
                        self._check_deadline(deadline)
                        if not _on_site(page["url"], origin):
                            raise RestrictedPage("翻页后跳转至其他站点")
                        rich_content = len((page.get("raw_markdown") or page.get("markdown") or "").strip()) >= 400
                        use_llm_now = (attempt == len(LISTING_RETRY_DELAYS)) or (attempt == 0 and not self.status.pages and rich_content)
                        rows, scoped = extract_listing_records(
                            page, origin, feed,
                            listing_decider=self.listing_decider if use_llm_now else None,
                        )
                        fresh = any(url not in seen for url in rows)
                        if fresh:
                            break
                        if attempt < len(LISTING_RETRY_DELAYS):
                            self._check_deadline(deadline)
                            time.sleep(LISTING_RETRY_DELAYS[attempt])
                            page = self.browser._read_current(origin.hostname, include_controls=True)
                    if not fresh:
                        reason = "翻页后未发现新文章链接" if self.status.pages else "渲染后的发布列表没有匹配的文章链接"
                        raise BrowserError(reason)

                    self.status.pages += 1
                    report_task(
                        "website", feed.id, feed.name, "running", phase="listing",
                        pages=self.status.pages, detail_pages=details_read, items=len(articles),
                    )
                    page_dates = []
                    for url, (title, raw_date, pinned) in rows.items():
                        date = parse_publication_date(raw_date, source_zone, feed.article_date_format) or ""
                        new_regular_row = not pinned and url not in regular_urls
                        if new_regular_row:
                            regular_urls.add(url)
                        document = is_listing_document(url)
                        position = publication_position(date, document_window if document else window, source_zone)
                        if url in seen:
                            if url not in unresolved or position == "uncertain":
                                if new_regular_row:
                                    page_dates.append(date or seen[url])
                                continue
                            unresolved.discard(url)
                        detail = None
                        detail_attempted = not document and position == "uncertain"
                        if detail_attempted:
                            self._check_deadline(deadline)
                            if detail_browser is None:
                                detail_browser = self.browser._new_detail_browser()
                            report_task(
                                "website", feed.id, feed.name, "running", phase="detail",
                                detail_pages=details_read, items=len(articles),
                            )
                            details_read += 1
                            try:
                                detail = self._detail_article(
                                    detail_browser, origin, url, feed, source_zone,
                                    listing_title=title, published_at=date,
                                )
                            except BrowserError:
                                detail = None
                            if detail and detail.published_at:
                                date = detail.published_at
                                position = publication_position(date, window, source_zone)
                        seen[url] = date
                        self.status.links = len(seen)
                        if new_regular_row:
                            page_dates.append(date)
                        if position == "uncertain":
                            unresolved.add(url)
                        elif position == "inside":
                            if detail:
                                detail.published_at = date
                                articles.setdefault(detail.url, detail)
                            elif title:
                                articles.setdefault(url, ParsedArticle(title, url, date, guid=url))
                                if feed.extract_website_content and not document and not detail_attempted:
                                    pending_content.add(url)

                    print(f"[Crawl4AI] {feed.name}: 已读第 {self.status.pages} 页，时间范围内 {len(articles)} 条，回查详情 {details_read} 条")
                    report_task(
                        "website", feed.id, feed.name, "running", phase="listing",
                        detail_pages=details_read, items=len(articles),
                    )
                    stop_reason = coverage.observe(page_dates, scoped=scoped)
                    end_confirmed = pagination_end_confirmed(page)
                    if end_confirmed or stop_reason:
                        self.status.exhausted = end_confirmed
                        self.status.stop_reason = "listing_exhausted" if end_confirmed else stop_reason
                        if self.status.stop_reason == "window_covered_inferred":
                            print(f"[Crawl4AI] {feed.name}: 按已读页面的发布日期顺序提前停止")
                        break
                    action = resolve_next_page(page, decider=self.pagination_decider)
                    if action is None:
                        self.status.exhausted = True
                        self.status.stop_reason = "listing_exhausted"
                        break
                    if limit and len(articles) >= limit:
                        self.status.stop_reason = "item_limit"
                        self.status.error = "达到条数上限，尚未确认已覆盖时间范围"
                        break
                    self._check_deadline(deadline)
                    page = _advance(self.browser, origin, page["url"], action)
                except ChannelTimeLimitReached as error:
                    self.status.stop_reason = "time_limit"
                    self.status.error = str(error)
                    break
                except VisitLimitReached as error:
                    self.status.stop_reason = "visit_limit"
                    self.status.error = str(error)
                    break
                except BrowserError as error:
                    if deadline is not None and time.monotonic() >= deadline:
                        minutes = int(round(self.channel_timeout / 60)) if self.channel_timeout else 5
                        self.status.stop_reason = "time_limit"
                        self.status.error = f"达到单渠道采集时间上限（{minutes} 分钟）"
                        break
                    if not self.status.pages:
                        raise
                    self.status.stop_reason = "listing_error"
                    self.status.error = str(error)
                    break

            for article in list(articles.values())[:limit or None]:
                if article.url not in pending_content:
                    continue
                try:
                    self._check_deadline(deadline)
                except ChannelTimeLimitReached as error:
                    if not self.status.error:
                        self.status.stop_reason = "time_limit"
                        self.status.error = str(error)
                    break
                if detail_browser is None:
                    detail_browser = self.browser._new_detail_browser()
                report_task(
                    "website", feed.id, feed.name, "running", phase="detail",
                    detail_pages=details_read, items=len(articles),
                )
                details_read += 1
                try:
                    detail = self._detail_article(
                        detail_browser, origin, article.url, feed, source_zone,
                        listing_title=article.title, published_at=article.published_at,
                    )
                except VisitLimitReached as error:
                    details_read -= 1
                    if not self.status.error:
                        self.status.stop_reason = "visit_limit"
                        self.status.error = str(error)
                    break
                except BrowserError:
                    if deadline is not None and time.monotonic() >= deadline:
                        details_read -= 1
                        minutes = int(round(self.channel_timeout / 60)) if self.channel_timeout else 5
                        if not self.status.error:
                            self.status.stop_reason = "time_limit"
                            self.status.error = f"达到单渠道采集时间上限（{minutes} 分钟）"
                        break
                    continue
                if detail:
                    article.content = detail.content
                    article.summary = detail.summary
                    article.author = detail.author
            if pending_content:
                report_task(
                    "website", feed.id, feed.name, "running", phase="filtering",
                    detail_pages=details_read, items=len(articles),
                )
        finally:
            if hasattr(self.browser, "_deadline"):
                self.browser._deadline = None
            if detail_browser is not None and detail_browser is not self.browser:
                detail_browser.last_navigation = {}
                detail_browser.close()

        if unresolved:
            warning = f"{len(unresolved)} 条记录的公开发布时间无法核实"
            self.status.error = f"{self.status.error}，{warning}" if self.status.error else warning
        if limit and len(articles) > limit:
            self.status.stop_reason = "item_limit"
            self.status.error = self.status.error or "条数上限截断了时间范围内的结果"
        if self.status.error:
            print(f"[Crawl4AI] {feed.name}: {self.status.error}")
        return list(articles.values())[:limit or None]
