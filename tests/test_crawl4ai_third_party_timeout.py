import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from trendradar.crawler.agent_browser.browser_policy import (
    BrowserError,
    RestrictedPage,
    _is_transient_error,
)
from trendradar.crawler.agent_browser.crawl4ai_worker import (
    BrowserWorker,
    _registrable_domain,
)


def _make_route(url: str, resource_type: str = "script", *, is_navigation: bool = False):
    route = Mock()
    route.request = SimpleNamespace(
        url=url,
        resource_type=resource_type,
        is_navigation_request=lambda: is_navigation,
    )
    route.continue_ = AsyncMock()
    route.abort = AsyncMock()
    route.fetch = AsyncMock()
    route.fulfill = AsyncMock()
    return route


class RegistrableDomainTests(unittest.TestCase):
    def test_handles_multipart_suffixes_subdomains_and_ip(self):
        self.assertEqual(_registrable_domain("www.csrc.gov.cn"), "csrc.gov.cn")
        self.assertEqual(_registrable_domain("static.csrc.gov.cn."), "csrc.gov.cn")
        self.assertEqual(_registrable_domain("dcs.conac.cn"), "conac.cn")
        self.assertEqual(_registrable_domain("sub.hkex.com.hk"), "hkex.com.hk")
        self.assertEqual(_registrable_domain("127.0.0.1"), "127.0.0.1")
        self.assertEqual(_registrable_domain(""), "")


class TransientErrorTests(unittest.TestCase):
    def test_playwright_goto_timeout_is_transient_but_restricted_page_is_not(self):
        self.assertTrue(_is_transient_error(BrowserError("Page.goto: Timeout 12000ms exceeded")))
        self.assertTrue(_is_transient_error(BrowserError("request timed out")))
        self.assertFalse(_is_transient_error(RestrictedPage("Page.goto: Timeout 12000ms exceeded")))


class SubresourceRouteAndFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_route_policy_and_circuit_breaker(self):
        worker = BrowserWorker(12)
        worker._site_domain = _registrable_domain("www.csrc.gov.cn")
        self.assertEqual(worker._third_party_timeout_ms, 3000)

        # Navigation request always continues
        nav = _make_route("https://other.example/doc", "document", is_navigation=True)
        await worker._handle_subresource_route(nav)
        nav.continue_.assert_awaited_once()
        nav.fetch.assert_not_awaited()

        # Same-site subdomain always continues
        same_site = _make_route("https://static.csrc.gov.cn/app.js", "script")
        await worker._handle_subresource_route(same_site)
        same_site.continue_.assert_awaited_once()
        same_site.fetch.assert_not_awaited()

        # Non-essential third-party media/font/beacon is aborted immediately
        for rtype in ("image", "media", "font", "beacon", "ping"):
            r = _make_route("https://cdn.example.com/asset", rtype)
            await worker._handle_subresource_route(r)
            r.abort.assert_awaited_once_with("blockedbyclient")
            r.fetch.assert_not_awaited()

        # Healthy third-party script is fetched with short timeout and fulfilled
        fake_resp = object()
        healthy = _make_route("https://fxsjcj.kaipuyun.cn/a.js", "script")
        healthy.fetch.return_value = fake_resp
        await worker._handle_subresource_route(healthy)
        healthy.fetch.assert_awaited_once_with(timeout=3000)
        healthy.fulfill.assert_awaited_once_with(response=fake_resp)

        # Slow/failing third-party script times out, aborts, and trips host circuit breaker
        slow1 = _make_route("https://dcs.conac.cn/badge1.js", "script")
        slow1.fetch.side_effect = TimeoutError("timed out")
        await worker._handle_subresource_route(slow1)
        slow1.fetch.assert_awaited_once_with(timeout=3000)
        slow1.abort.assert_awaited_once_with("timedout")
        self.assertIn("dcs.conac.cn", worker._slow_third_party_hosts)

        slow2 = _make_route("https://dcs.conac.cn/badge2.js", "script")
        await worker._handle_subresource_route(slow2)
        slow2.fetch.assert_not_awaited()
        slow2.abort.assert_awaited_once_with("timedout")

        # close() resets session caches
        await worker.close()
        self.assertEqual(worker._slow_third_party_hosts, set())
        self.assertEqual(worker._routed_pages, set())
        self.assertEqual(worker._site_domain, "")

    async def test_remember_page_registers_route_once_per_page(self):
        worker = BrowserWorker(12)
        page = SimpleNamespace(route=AsyncMock())
        await worker._remember_page(page, url="https://www.csrc.gov.cn/csrc/c101971/zfxxgk_zdgk.shtml")
        await worker._remember_page(page, url="https://www.csrc.gov.cn/csrc/c101971/zfxxgk_zdgk.shtml")
        self.assertEqual(worker._site_domain, "csrc.gov.cn")
        page.route.assert_awaited_once()

    async def test_open_falls_back_to_domcontentloaded_on_networkidle_timeout(self):
        worker = BrowserWorker(12)
        url = "https://www.csrc.gov.cn/csrc/c101971/zfxxgk_zdgk.shtml"
        fake_page = SimpleNamespace(
            url=url,
            route=AsyncMock(),
            wait_for_load_state=AsyncMock(),
            title=AsyncMock(return_value="政府信息公开"),
            evaluate=AsyncMock(return_value={"entries": [], "groups": []}),
        )
        timeout_result = SimpleNamespace(success=False, status_code=None, error_message="Page.goto: Timeout 12000ms exceeded")
        ok_result = SimpleNamespace(
            success=True,
            status_code=200,
            error_message="",
            url=url,
            redirected_url=url,
            title="政府信息公开",
            metadata={"title": "政府信息公开"},
            markdown=SimpleNamespace(fit_markdown="行政处罚决定", raw_markdown="行政处罚决定"),
            links={},
            tables=[],
        )

        class FakeCrawler:
            def __init__(self, config):
                self.crawler_strategy = SimpleNamespace(set_hook=Mock())
                self.arun = AsyncMock(side_effect=[timeout_result, ok_result])

            async def start(self):
                worker.page = fake_page

            async def close(self):
                pass

        class FakeRunConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_crawl4ai = SimpleNamespace(
            AsyncWebCrawler=FakeCrawler,
            BrowserConfig=lambda **kwargs: kwargs,
            CacheMode=SimpleNamespace(DISABLED="disabled"),
            CrawlerRunConfig=FakeRunConfig,
            PruningContentFilterLXML=lambda: object(),
            DefaultMarkdownGenerator=lambda **kwargs: kwargs,
        )
        fake_filter = SimpleNamespace(PruningContentFilterLXML=lambda: object())
        fake_md = SimpleNamespace(DefaultMarkdownGenerator=lambda **kwargs: kwargs)

        with patch.dict(sys.modules, {
            "crawl4ai": fake_crawl4ai,
            "crawl4ai.content_filter_strategy": fake_filter,
            "crawl4ai.markdown_generation_strategy": fake_md,
        }):
            payload = await worker._open(url, include_controls=True)

        self.assertEqual(payload["status"], 200)
        self.assertEqual(payload["title"], "政府信息公开")
        self.assertEqual(worker.crawler.arun.await_count, 2)
        first_cfg = worker.crawler.arun.call_args_list[0].kwargs["config"].kwargs
        second_cfg = worker.crawler.arun.call_args_list[1].kwargs["config"].kwargs
        self.assertEqual(first_cfg["wait_until"], "networkidle")
        self.assertFalse(first_cfg["js_only"])
        self.assertEqual(second_cfg["wait_until"], "domcontentloaded")
        self.assertTrue(second_cfg["js_only"])
        fake_page.wait_for_load_state.assert_awaited_once_with("domcontentloaded", timeout=2000)


if __name__ == "__main__":
    unittest.main()
