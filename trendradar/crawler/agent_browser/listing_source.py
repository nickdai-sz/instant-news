"""Default and URL-specific ways to observe and traverse publication listings."""

from dataclasses import dataclass, field

from trendradar.core.visit_budget import VisitLimitReached

from ..article import ParsedArticle
from .adapter_contract import ListingPage, ListingRecord, WebsiteAdapter
from .adapter_session import AdapterSession
from .browser_policy import BrowserError, _on_site
from .listing_records import page_records
from .pagination import _advance, pagination_end_confirmed, resolve_next_page


class AdapterError(BrowserError):
    """An error in the adapter selected for the current URL."""


@dataclass(frozen=True)
class ListingObservation:
    rows: dict
    scoped: bool
    recognized: bool = True
    publication_descending: bool = False
    empty_confirmed: bool = False
    partial_dates: dict[str, str] = field(default_factory=dict)


class GenericListingSource:
    def __init__(self, browser, feed, *, listing_decider, pagination_decider):
        self.browser = browser
        self.feed = feed
        self.listing_decider = listing_decider
        self.pagination_decider = pagination_decider
        self.detail_reader = None

    def open(self, window):
        return self.browser._listing_page(self.feed.url)

    def read(self, origin):
        return self.browser._listing_snapshot(origin.hostname)

    def page_url(self, page):
        return page["url"]

    def _confirm_listing(self, page):
        candidates = page.get("article_candidates") or ()
        if not candidates or self.listing_decider is None:
            raise BrowserError("无法从页面结构确认主发布列表")
        selected = self.listing_decider(page)
        candidate = next((group for group in candidates if type(selected) is int and group["id"] == selected), None)
        if candidate is None:
            raise BrowserError("无法从候选区域确认主发布列表")
        return {
            **page,
            "articles": candidate["articles"],
            "articles_scoped": candidate["scoped"],
            "article_scope": "semantic",
            "publication_descending": candidate["publication_descending"],
        }

    def observe(self, page, origin, *, final_attempt):
        automatic = self.feed.automatic_listing
        if automatic and final_attempt:
            scope = page.get("article_scope")
            if scope == "ambiguous" or (scope == "unscoped" and page.get("article_candidates")):
                page = self._confirm_listing(page)
        partial_dates = {}
        rows, scoped = page_records(page, origin, self.feed, partial_dates=partial_dates)
        return ListingObservation(
            rows, scoped, recognized=not automatic or page.get("article_scope") == "semantic",
            publication_descending=bool(page.get("publication_descending")),
            empty_confirmed=automatic and bool(page.get("listing_empty_confirmed")),
            partial_dates=partial_dates,
        )

    def end_confirmed(self, page):
        return self.feed.automatic_listing and pagination_end_confirmed(page)

    def next_page(self, page):
        return resolve_next_page(
            page, explicit_next=bool(self.feed.next_page_selector), decider=self.pagination_decider,
        )

    def advance(self, origin, page, action):
        _advance(self.browser, origin, page["url"], action)
        return self.read(origin)


class AdaptedListingSource:
    def __init__(self, browser, feed, adapter: WebsiteAdapter):
        self.feed = feed
        self.adapter = adapter
        self.session = AdapterSession(browser, feed.url)
        self.detail_reader = self._call("加载详情接口", getattr, adapter, "read_detail", None)
        if self.detail_reader is not None and not callable(self.detail_reader):
            raise AdapterError("网站适配器的 read_detail 须为可调用方法")

    def _call(self, step, method, *args):
        try:
            return method(*args)
        except VisitLimitReached:
            raise
        except Exception as error:
            reason = str(error) if isinstance(error, BrowserError) else type(error).__name__
            raise AdapterError(f"网站适配器{step}失败（{reason}）") from error

    def open(self, window):
        self._call("打开列表", self.adapter.open, self.session, window)
        return self.read(None)

    def read(self, origin):
        if not self.session.current_url:
            raise AdapterError("网站适配器未打开列表页")
        page = self._call("读取列表", self.adapter.read, self.session)
        if (
            not isinstance(page, ListingPage)
            or page.url != self.session.current_url
            or not isinstance(page.records, tuple)
            or (
                page.next_page is not None
                and (not isinstance(page.next_page, str) or not page.next_page.strip())
            )
            or any(
                type(value) is not bool
                for value in (page.scoped, page.publication_descending, page.end_confirmed, page.empty_confirmed)
            )
            or (page.end_confirmed and page.next_page is not None)
            or (page.empty_confirmed and (page.records or not page.scoped or page.next_page is not None))
        ):
            raise AdapterError("网站适配器返回了无效的列表页")
        return page

    def page_url(self, page):
        return page.url

    def observe(self, page, origin, *, final_attempt):
        records = []
        for row in page.records:
            if (
                not isinstance(row, ListingRecord)
                or not isinstance(row.url, str) or not row.url.strip()
                or not isinstance(row.title, str) or not row.title.strip()
                or not isinstance(row.published, str)
                or type(row.pinned) is not bool
            ):
                raise AdapterError("网站适配器返回了无效的发布记录")
            records.append({"url": row.url, "title": row.title, "published": row.published, "pinned": row.pinned})
        rows, scoped = page_records({
            "url": page.url,
            "articles": records,
            "article_scope": "semantic",
            "articles_scoped": page.scoped,
        }, origin, self.feed, preserve_route_fragment=True)
        return ListingObservation(
            rows, scoped, publication_descending=page.publication_descending, empty_confirmed=page.empty_confirmed,
        )

    def end_confirmed(self, page):
        return page.end_confirmed

    def next_page(self, page):
        return page.next_page

    def advance(self, origin, page, action):
        self._call("翻页", self.adapter.advance, self.session, action)
        return self.read(origin)

    def read_detail(self, browser, origin, url):
        session = AdapterSession(browser, self.feed.url)
        session.open(url)
        article = self._call("读取详情", self.detail_reader, session)
        if article is not None and (
            not isinstance(article, ParsedArticle)
            or not isinstance(article.url, str) or not _on_site(article.url, origin)
            or not isinstance(article.title, str) or not article.title.strip()
            or any(
                value is not None and not isinstance(value, str)
                for value in (article.published_at, article.summary, article.author, article.guid, article.content)
            )
        ):
            raise AdapterError("网站适配器返回了无效的详情记录")
        return article
