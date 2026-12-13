"""Collect in an isolated Crawl4AI browser session."""

import time

from trendradar.core.visit_budget import check_visit, count_visit

from .browser_policy import (
    CHALLENGE_TITLE_LABELS, BrowserError, RestrictedPage,
    _is_transient_error, _normalize_host, _on_site, _public_address, _same_site_host,
)
from .crawl4ai_session import Crawl4AISession
from .extraction import choose_detail_with_llm, choose_listing_with_llm
from .pagination import choose_next_with_llm
from .website_collection import WebsiteCollector


class AgentBrowser:
    def __init__(
        self, *, timeout=12, interval=2, channel_timeout=300,
        default_timezone="", pagination_decider=None,
        listing_decider=None, detail_decider=None,
        runtime_python="", llm_config=None, ai_config=None,
    ):
        self.runtime_python = runtime_python
        self.timeout = timeout
        self.interval = interval
        self.channel_timeout = channel_timeout
        self._deadline = None
        self._runtime = None
        self._navigation_origin = None
        self.llm_config = dict(llm_config or {})
        self._ai_config = ai_config or {}

        if self.llm_config.get("enabled") and self._ai_config.get("MODEL"):
            if listing_decider is None:
                def listing_decider(page):
                    return choose_listing_with_llm(self, page)
            if pagination_decider is None:
                def pagination_decider(page):
                    return choose_next_with_llm(self, page)
            if detail_decider is None:
                def detail_decider(browser, page):
                    return choose_detail_with_llm(browser, page)

        self._collector = WebsiteCollector(
            self, default_timezone=default_timezone,
            channel_timeout=channel_timeout,
            pagination_decider=pagination_decider,
            listing_decider=listing_decider,
            detail_decider=detail_decider,
        )
        self.last_navigation = {}

    def _remaining_seconds(self) -> float | None:
        if self._deadline is None:
            return None
        return self._deadline - time.monotonic()

    def _run(self, *args):
        if args[0] in {"open", "click"}:
            count_visit()
        if self._runtime is None:
            if args[0] != "open":
                raise BrowserError("Crawl4AI 会话尚未打开页面")
            options = {"timeout": self.timeout}
            if self.runtime_python:
                options["runtime_python"] = self.runtime_python
            self._runtime = Crawl4AISession(**options)
        if args[0] != "close" and self._deadline is not None:
            remaining = self._remaining_seconds()
            if remaining is not None and remaining <= 0:
                raise BrowserError("达到单渠道采集时间上限")
            return self._runtime.run(*args, max_wait=remaining)
        return self._runtime.run(*args)

    def _llm_extract(self, instruction: str, content: str, schema: dict, required_key: str, *, max_tokens=1800) -> dict:
        config = self._ai_config
        settings = {
            "provider": config["MODEL"],
            "api_token": config.get("API_KEY") or None,
            "base_url": config.get("API_BASE") or None,
            "timeout": config.get("TIMEOUT", 120),
        }
        return self._run("llm", settings, instruction, content, schema, required_key, max_tokens)

    def _pace_navigation(self, host: str) -> None:
        check_visit()
        delay = self.last_navigation.get(host, 0) + self.interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last_navigation[host] = time.monotonic()

    def _validate_page(self, page, host: str) -> dict:
        if not isinstance(page, dict) or not isinstance(page.get("url"), str) or not page["url"]:
            raise BrowserError("无法读取渲染后的页面")
        page_url = page["url"]
        status = int(page.get("status") or 0)
        final = _public_address(page_url)
        if not final or not _same_site_host(host, final.hostname):
            raise RestrictedPage("跳转至其他站点，请核对渠道入口")
        if self._navigation_origin is not None and not _on_site(page_url, self._navigation_origin):
            raise RestrictedPage("跳转至其他站点，请核对渠道入口")
        raw_title = page.get("title")
        title = raw_title.lower() if isinstance(raw_title, str) else ""
        if status in {401, 403, 407, 429, 451} or any(label in title for label in CHALLENGE_TITLE_LABELS):
            raise RestrictedPage(f"网站访问受限（HTTP {status}）" if status >= 400 else "网站要求完成验证")
        if status >= 400:
            raise BrowserError(f"HTTP {status}")
        return page

    def _open_page(self, url: str, *, include_controls: bool = False) -> dict:
        origin = _public_address(url)
        host = _normalize_host(origin.hostname) if origin else ""
        if not host:
            raise BrowserError("渠道地址缺少有效域名")
        self._navigation_origin = origin
        for attempt in range(2):
            try:
                self._pace_navigation(host)
                page = self._run("open", url, include_controls)
                return self._validate_page(page, host)
            except BrowserError as error:
                if attempt == 1 or not _is_transient_error(error):
                    raise
                check_visit()
                time.sleep(1)

    def _read_current(self, host: str, *, include_controls: bool = False) -> dict:
        page = self._run("read", include_controls)
        return self._validate_page(page, host)

    def _new_detail_browser(self):
        # A detail visit must not replace the current AJAX listing page.
        detail_browser = AgentBrowser(
            timeout=self.timeout, interval=self.interval,
            channel_timeout=self.channel_timeout,
            default_timezone=self._collector.default_timezone,
            runtime_python=self.runtime_python, llm_config=self.llm_config,
            ai_config=self._ai_config,
        )
        detail_browser._deadline = self._deadline
        detail_browser.last_navigation = self.last_navigation
        return detail_browser

    def fetch(self, feed, *, window=None):
        return self._collector.fetch(feed, window=window)

    @property
    def listing_error(self):
        return self._collector.status.error

    @property
    def listing_pages(self):
        return self._collector.status.pages

    @property
    def listing_links(self):
        return self._collector.status.links

    @property
    def listing_exhausted(self):
        return self._collector.status.exhausted

    @property
    def listing_stop_reason(self):
        return self._collector.status.stop_reason

    def _close_session(self):
        try:
            if self._runtime is not None:
                self._run("close")
        except BrowserError as error:
            print(f"[Crawl4AI] 关闭会话失败: {error}")
        finally:
            self._runtime = None
            self._navigation_origin = None

    def close(self):
        self._close_session()
        self.last_navigation.clear()
