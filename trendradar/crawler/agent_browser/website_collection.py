"""Collect from a publication listing using a supplied browser session."""

import time
from collections import Counter
from dataclasses import dataclass, replace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from trendradar.core.collection_progress import report_task
from trendradar.core.visit_budget import VisitLimitReached

from ..article import ParsedArticle
from .adapter_loader import load_website_adapter
from .browser_policy import BrowserError, RestrictedPage, _on_site
from .detail_publication import verify_detail_publication
from .listing_records import is_listing_document
from .listing_source import AdaptedListingSource, AdapterError, GenericListingSource
from .listing_window import ListingCoverage, publication_position
from .pagination import _advance, resolve_next_page
from .publication_date import parse_publication_date
from .website import discover_article_urls, extract_url_date, parse_article_with_reason


LISTING_RETRY_DELAYS = (1, 2)


@dataclass
class ListingStatus:
    error: str | None = None
    pages: int = 0
    links: int = 0
    exhausted: bool = False
    stop_reason: str = ""


class WebsiteCollector:
    """Coordinate listing, pagination and detail reads without owning the driver."""

    def __init__(
        self, browser, *, default_timezone="", skip_before_date=None,
        pagination_decider=None, listing_decider=None,
    ):
        self.browser = browser
        self.default_timezone = default_timezone
        self.skip_before_date = skip_before_date
        self.pagination_decider = pagination_decider
        self.listing_decider = listing_decider
        self.status = ListingStatus()

    def _listing_urls(self, feed, window, budget):
        page = self.browser._listing_page(feed.url)
        origin = urlsplit(page["url"])
        urls = {}
        pages_read = 0
        while True:
            try:
                for attempt in range(len(LISTING_RETRY_DELAYS) + 1):
                    if not _on_site(page["url"], origin):
                        raise RestrictedPage("翻页后跳转至其他站点")
                    found = discover_article_urls(page["html"], page["url"], feed.article_path)
                    fresh = any(url not in urls for url in found)
                    if fresh and (urls or window is None):
                        break
                    if attempt < len(LISTING_RETRY_DELAYS):
                        time.sleep(LISTING_RETRY_DELAYS[attempt])
                        page = self.browser._listing_snapshot(origin.hostname)
                if not fresh:
                    raise BrowserError("翻页后未发现新文章链接" if urls else "渲染后的发布列表没有匹配的文章链接")

                urls.update(dict.fromkeys(found))
                pages_read += 1
                report_task("website", feed.id, feed.name, "running", phase="listing", pages=pages_read)
                if window is None and len(urls) >= (feed.max_items or 10):
                    break
                action = resolve_next_page(page, decider=self.pagination_decider)
                if action is None:
                    break
                # Preserve enough visits to read the article links we already found.
                if budget is not None and budget.limit - budget.count <= len(urls):
                    budget.stopped = True
                    self.status.error = "剩余访问额度用于已发现的详情页，列表未读完"
                    break
                _advance(self.browser, origin, page["url"], action)
                page = self.browser._listing_snapshot(origin.hostname)
            except (BrowserError, VisitLimitReached) as error:
                if not urls:
                    raise
                self.status.error = str(error)
                break
        return list(urls), pages_read

    def _detail_article(self, detail_browser, origin, url, feed, source_zone, *, listing_title="", partial_date=""):
        final, html = detail_browser._page(url)
        if not _on_site(final, origin):
            raise RestrictedPage("文章详情跳转至其他站点")
        article, _ = parse_article_with_reason(
            html, final, source_zone, feed.article_date_format, feed.summary_from_body,
            require_summary=False, explicit_publication_only=True,
        )
        if article is None and partial_date:
            published_at = verify_detail_publication(detail_browser, final, listing_title, partial_date, source_zone)
            if published_at:
                article, _ = parse_article_with_reason(
                    html, final, source_zone, feed.article_date_format, feed.summary_from_body,
                    require_summary=False, explicit_publication_only=True,
                    verified_title=listing_title, verified_published_at=published_at,
                )
        return article

    def _fetch_window(self, feed, window, source):
        page = source.open(window)
        origin = urlsplit(source.page_url(page))
        source_zone = feed.article_timezone or self.default_timezone
        document_listing = bool(feed.listing_document_hosts)
        document_window = window
        if window is not None and (document_listing or feed.automatic_listing):
            # The publisher supplies disclosure dates at calendar-day precision.
            document_window = replace(
                window, zone=ZoneInfo(source_zone) if source_zone else window.zone, date_only_by_calendar=True,
            )
        if document_listing:
            window = document_window
        coverage = ListingCoverage(
            document_window, source_zone, feed.listing_newest_first,
            infer_order=feed.automatic_listing and feed.infer_listing_order,
        )
        regular_urls = set()
        seen = {}
        articles = {}
        unresolved = set()
        incomplete_rows = False
        details_read = 0
        limit = max(feed.max_items, 0)
        detail_browser = None

        try:
            while True:
                try:
                    for attempt in range(len(LISTING_RETRY_DELAYS) + 1):
                        if not _on_site(source.page_url(page), origin):
                            raise RestrictedPage("翻页后跳转至其他站点")
                        final_attempt = attempt == len(LISTING_RETRY_DELAYS)
                        observation = source.observe(page, origin, final_attempt=final_attempt)
                        rows, scoped = observation.rows, observation.scoped
                        if observation.empty_confirmed and not self.status.pages:
                            self.status.exhausted = True
                            self.status.stop_reason = "listing_exhausted"
                            return []
                        fresh = observation.recognized and any(url not in seen for url in rows)
                        if fresh and (scoped or self.status.pages):
                            break
                        if attempt < len(LISTING_RETRY_DELAYS):
                            time.sleep(LISTING_RETRY_DELAYS[attempt])
                            page = source.read(origin)
                    if not fresh:
                        reason = "翻页后未发现新文章链接" if self.status.pages else "渲染后的发布列表没有匹配的文章链接"
                        raise BrowserError(reason)

                    incomplete_rows |= feed.automatic_listing and not scoped
                    self.status.pages += 1
                    report_task(
                        "website", feed.id, feed.name, "running", phase="listing",
                        pages=self.status.pages, detail_pages=details_read, items=len(articles),
                    )
                    page_dates = []
                    for url, (title, raw_date, pinned) in rows.items():
                        date = parse_publication_date(raw_date, source_zone, feed.article_date_format) or ""
                        listing_date = date
                        new_regular_row = not pinned and url not in regular_urls
                        if new_regular_row:
                            regular_urls.add(url)
                        document = document_listing or (feed.automatic_listing and is_listing_document(url))
                        position = publication_position(date, document_window if document else window, source_zone)
                        if url in seen:
                            if url not in unresolved or position == "uncertain":
                                if new_regular_row:
                                    page_dates.append(listing_date if feed.automatic_listing else seen[url] or date)
                                continue
                            unresolved.discard(url)
                        detail = None
                        if not document and (position == "uncertain" or (position == "inside" and feed.summary_from_body)):
                            if detail_browser is None:
                                detail_browser = self.browser._new_detail_browser(origin)
                            report_task(
                                "website", feed.id, feed.name, "running", phase="detail",
                                detail_pages=details_read, items=len(articles),
                            )
                            details_read += 1
                            try:
                                if source.detail_reader is None:
                                    detail = self._detail_article(
                                        detail_browser, origin, url, feed, source_zone,
                                        listing_title=title, partial_date=observation.partial_dates.get(url, ""),
                                    )
                                else:
                                    detail = source.read_detail(detail_browser, origin, url)
                                    if detail and detail.published_at:
                                        detail.published_at = parse_publication_date(
                                            detail.published_at, source_zone, feed.article_date_format,
                                        )
                            except AdapterError:
                                raise
                            except BrowserError:
                                detail = None
                            if position == "uncertain" and detail and detail.published_at:
                                date = detail.published_at
                                position = publication_position(date, window, source_zone)
                        seen[url] = date
                        self.status.links = len(seen)
                        if new_regular_row:
                            page_dates.append(listing_date if feed.automatic_listing else date)
                        if position == "uncertain":
                            unresolved.add(url)
                        elif position == "inside":
                            if detail:
                                detail.published_at = date
                                articles.setdefault(detail.url, detail)
                            elif title:
                                articles.setdefault(url, ParsedArticle(title, url, date, guid=url))

                    print(f"[Agent Browser] {feed.name}: 已读第 {self.status.pages} 页，时间范围内 {len(articles)} 条，回查详情 {details_read} 条")
                    report_task(
                        "website", feed.id, feed.name, "running", phase="listing",
                        detail_pages=details_read, items=len(articles),
                    )
                    stop_reason = coverage.observe(
                        page_dates, scoped=scoped, declared=observation.publication_descending,
                    )
                    end_confirmed = source.end_confirmed(page)
                    if end_confirmed or stop_reason:
                        self.status.exhausted = end_confirmed
                        self.status.stop_reason = "listing_exhausted" if end_confirmed else stop_reason
                        if self.status.stop_reason == "window_covered_inferred":
                            print(f"[Agent Browser] {feed.name}: 按已读页面的发布日期顺序提前停止")
                        break
                    action = source.next_page(page)
                    if action is None:
                        if feed.automatic_listing:
                            self.status.stop_reason = "listing_end_unconfirmed"
                            self.status.error = "无法确认发布列表已读完"
                        else:
                            self.status.exhausted = True
                            self.status.stop_reason = "listing_exhausted"
                        break
                    if limit and len(articles) >= limit:
                        self.status.stop_reason = "item_limit"
                        self.status.error = "达到条数上限，尚未确认已覆盖时间范围"
                        break
                    page = source.advance(origin, page, action)
                except VisitLimitReached as error:
                    self.status.stop_reason = "visit_limit"
                    self.status.error = str(error)
                    break
                except BrowserError as error:
                    if not self.status.pages:
                        raise
                    self.status.stop_reason = "listing_error"
                    self.status.error = str(error)
                    break
        finally:
            if detail_browser is not None and detail_browser is not self.browser:
                detail_browser.last_navigation = {}
                detail_browser.close()

        if unresolved:
            warning = f"{len(unresolved)} 条记录的公开发布时间无法核实"
            self.status.error = f"{self.status.error}，{warning}" if self.status.error else warning
        if incomplete_rows:
            warning = "部分发布行未能逐一核对"
            self.status.error = f"{self.status.error}，{warning}" if self.status.error else warning
        if limit and len(articles) > limit:
            self.status.stop_reason = "item_limit"
            self.status.error = self.status.error or "条数上限截断了时间范围内的结果"
        if self.status.error:
            print(f"[Agent Browser] {feed.name}: {self.status.error}")
        return list(articles.values())[:limit or None]

    def fetch(self, feed, *, window=None, budget=None):
        self.status = ListingStatus()
        if feed.automatic_listing and urlsplit(feed.url).scheme == "https":
            adapter = load_website_adapter(feed.url)
            if adapter is not None:
                adapter_browser = self.browser._new_detail_browser(urlsplit(feed.url))
                try:
                    source = AdaptedListingSource(adapter_browser, feed, adapter)
                    return self._fetch_window(feed, window, source)
                finally:
                    # Each adapted listing has its own session and shares host throttling.
                    adapter_browser.last_navigation = {}
                    adapter_browser.close()

        self.browser.configure_listing(
            feed.listing_item_selector, feed.listing_date_selector, feed.listing_scope_selector, feed.next_page_selector,
        )
        if feed.automatic_listing or window is not None or feed.listing_document_hosts:
            source = GenericListingSource(
                self.browser, feed, listing_decider=self.listing_decider, pagination_decider=self.pagination_decider,
            )
            return self._fetch_window(feed, window, source)
        urls, pages_read = self._listing_urls(feed, window, budget)
        if self.status.error:
            print(f"[Agent Browser] {feed.name}: {self.status.error}")

        skipped_old = 0
        fresh_urls = urls
        if window is None and self.skip_before_date is not None:
            fresh_urls = []
            for url in urls:
                url_date = extract_url_date(url)
                if url_date is not None and url_date < self.skip_before_date:
                    skipped_old += 1
                    continue
                fresh_urls.append(url)
            if not fresh_urls and skipped_old:
                print(f"[Agent Browser] {feed.name}: 匹配 {len(urls)} 个链接，跳过 {skipped_old} 条旧日期链接（无新候选）")
                return []

        articles = []
        failures = 0
        failure_samples = []
        drop_reasons = Counter()
        parsed_count = 0
        visited = 0
        selected = fresh_urls if window else fresh_urls[:feed.max_items or 10]
        for url in selected:
            report_task(
                "website", feed.id, feed.name, "running", phase="detail",
                detail_pages=visited, items=len(articles),
            )
            try:
                final, html = self.browser._page(url)
            except VisitLimitReached:
                if not parsed_count:
                    raise
                break
            except RestrictedPage:
                if not articles:
                    raise
                print(f"[Agent Browser] {feed.name}: 有详情页受限，结束此渠道")
                break
            except BrowserError as error:
                failures += 1
                reason = str(error)
                if reason and reason not in failure_samples and len(failure_samples) < 2:
                    failure_samples.append(reason)
                continue
            visited += 1
            article, drop_reason = parse_article_with_reason(
                html, final, feed.article_timezone or self.default_timezone,
                feed.article_date_format, feed.summary_from_body, require_summary=window is None,
            )
            if article:
                parsed_count += 1
                if window and not window.includes(article.published_at, feed.article_timezone):
                    skipped_old += 1
                    continue
                articles.append(article)
                if window and feed.max_items > 0 and len(articles) >= feed.max_items:
                    break
            else:
                drop_reasons[drop_reason or "未知原因"] += 1

        parts = [f"读取 {pages_read} 个列表页", f"匹配 {len(urls)} 个链接"]
        if skipped_old:
            parts.append(f"时效范围外 {skipped_old} 条" if window else f"跳过旧链接 {skipped_old} 条")
        parts.append(f"保留 {len(articles)} 条，读取 {visited} 个详情页")
        failure_note = f"（{'; '.join(failure_samples)}）" if failure_samples else ""
        parts.append(f"访问失败 {failures} 条{failure_note}")
        if drop_reasons:
            dropped = sum(drop_reasons.values())
            summary = ", ".join(f"{reason}×{count}" for reason, count in drop_reasons.most_common(3))
            parts.append(f"解析丢弃 {dropped} 条（{summary}）")
        print(f"[Agent Browser] {feed.name}: " + "，".join(parts))
        report_task("website", feed.id, feed.name, "running", phase="filtering", detail_pages=visited)

        if not parsed_count:
            details = []
            if failure_samples:
                details.append("访问: " + "; ".join(failure_samples))
            if drop_reasons:
                details.append("解析: " + ", ".join(f"{reason}×{count}" for reason, count in drop_reasons.most_common(3)))
            suffix = f"（{'；'.join(details)}）" if details else ""
            raise BrowserError(f"详情访问失败，或详情缺少标题、发布日期、摘要{suffix}")
        return articles
