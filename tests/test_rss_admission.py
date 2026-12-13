import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from trendradar.crawler.agent_browser import AgentBrowser, BrowserError, RestrictedPage
from trendradar.crawler.agent_browser.extraction import extract_detail_article
from trendradar.crawler.rss.admission import admit_articles, publication_state
from trendradar.crawler.rss.fetcher import RSSFeedConfig, RSSFetcher
from trendradar.crawler.rss.parser import RSSParser
from trendradar.storage.base import RSSData, RSSItem
from trendradar.utils.time import format_iso_time_friendly


ZONE = ZoneInfo("Asia/Shanghai")
DAY = date(2026, 12, 7)
NOW = datetime(2026, 12, 7, 20, tzinfo=ZONE)
RULES = ([{"required": [], "normal": ["储能"], "filter": []}], [], [])


class PublicationDateTests(unittest.TestCase):
    def test_uses_shanghai_natural_day(self):
        cases = {
            "2026-12-06T15:59:59+00:00": "other_day",
            "2026-12-06T16:00:00+00:00": "today",
            "2026-12-07T11:59:59+00:00": "today",
            "2026-12-07T12:00:01+00:00": "future",
            "2026-12-07T16:00:00+00:00": "other_day",
            "2026-12-07": "today",
            "2026-12-06": "other_day",
            "": "missing_date",
            "2026-02-30": "missing_date",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(publication_state(source, DAY, NOW, ZONE), expected)

    def test_atom_updated_only_is_not_publication_date(self):
        feed = """<feed xmlns="http://www.w3.org/2005/Atom">
            <title>Updates</title>
            <entry><title>Article</title><id>article</id>
                <link href="https://example.org/news/one"/>
                <updated>2026-12-07T09:00:00Z</updated>
            </entry></feed>"""
        self.assertIsNone(RSSParser(require_publication_date=True).parse(feed)[0].published_at)
        self.assertTrue(RSSParser().parse(feed)[0].published_at)

    def test_date_only_display_does_not_add_a_time(self):
        self.assertEqual(format_iso_time_friendly("2026-12-07", ZONE.key), "12-07")
        self.assertEqual(format_iso_time_friendly("2026-12-07", ZONE.key, include_date=False), "")

    def test_website_routes_to_browser_and_extracts_detail_from_crawl4ai(self):
        feed = RSSFeedConfig("grid", "电网资讯", "https://example.org/releases/", kind="website")
        fetcher = RSSFetcher([feed])
        url = "https://example.org/releases/grid"
        listing = {"url": feed.url, "articles": [{"title": "电网扩建", "url": url, "published": ""}]}
        detail = {
            "url": url,
            "title": "电网扩建",
            "metadata": {},
            "markdown": "发布日期：2026年12月7日\n\n本次公布的电网扩建计划具体说明了建设周期、覆盖范围、投资额以及接入可再生能源的规划安排。",
        }
        details = Mock()
        details._open_page.return_value = detail
        with patch.object(fetcher.browser, "_open_page", return_value=listing), patch.object(
            fetcher.browser, "_new_detail_browser", return_value=details,
        ), patch.object(fetcher.session, "get") as rss_request:
            items, error = fetcher.fetch_feed(feed)
        self.assertIsNone(error)
        self.assertEqual([(item.title, item.published_at) for item in items], [("电网扩建", "2026-12-07")])
        rss_request.assert_not_called()

    def test_detail_extraction_handles_inline_chinese_date_and_missing_date(self):
        feed = RSSFeedConfig("grid", "电网资讯", "https://example.org/news/", kind="website", extract_website_content=True)
        page = {
            "url": "https://example.org/news/pv",
            "title": "光伏装机统计",
            "metadata": {"author": "张华"},
            "markdown": "发布时间：2026.12.7 08:05 来源：国家能源局\n\n今年前十一个月全国新增光伏并网容量保持稳步增长态势。",
        }
        item = extract_detail_article(page, page["url"], feed, ZONE.key)
        self.assertEqual(item.published_at, "2026-12-07T08:05:00+08:00")
        self.assertEqual(item.title, "光伏装机统计")
        self.assertEqual(item.author, "张华")

        missing = extract_detail_article(
            {"url": "https://example.org/news/nodate", "title": "无日期文章", "metadata": {}, "markdown": "正文内容"},
            "https://example.org/news/nodate", feed, ZONE.key,
        )
        self.assertIsNone(missing)

    def test_browser_handles_malformed_payloads_www_redirects_chinese_waf_and_retries(self):
        browser = AgentBrowser(interval=0)

        with patch.object(browser, "_run", side_effect=[
            BrowserError("Navigation failed: net::ERR_NETWORK_CHANGED"),
            {"url": "https://www.example.org/news/", "title": "News", "status": 200, "markdown": "ok"},
        ]), patch("trendradar.crawler.agent_browser.browser.time.sleep"):
            page = browser._open_page("https://example.org/news/")
        self.assertEqual((page["url"], page["markdown"]), ("https://www.example.org/news/", "ok"))

        with patch.object(browser, "_run", return_value={"status": 200}):
            with self.assertRaises(BrowserError):
                browser._open_page("https://example.org/news/")

        with patch.object(browser, "_run", return_value={
            "url": "https://example.org/news/", "title": "安全验证 - 请完成人机验证", "status": 200,
        }):
            with self.assertRaises(RestrictedPage):
                browser._open_page("https://example.org/news/")

        with patch.object(browser, "_run", return_value={"url": "https://evil.example/phish", "status": 200}):
            with self.assertRaises(RestrictedPage):
                browser._open_page("https://example.org/news/")

        browser.close()

    def test_fetcher_handles_missing_host_and_from_config_forwards_browser_options(self):
        bad_feed = RSSFeedConfig("bad", "Bad", "not-a-url", kind="website")
        fetcher = RSSFetcher([bad_feed])
        items, error = fetcher.fetch_feed(bad_feed)
        self.assertEqual(items, [])
        self.assertIn("域名", error)

        configured = RSSFetcher.from_config({
            "daily_admission": True,
            "browser": {"runtime_python": "/custom/python", "timeout": 20, "interval": 3},
            "feeds": [{"id": "site", "name": "Site", "kind": "website", "url": "https://example.org/news/"}],
        })
        self.assertTrue(configured.parser.require_publication_date)
        self.assertEqual(configured.browser.runtime_python, "/custom/python")
        self.assertEqual((configured.browser.timeout, configured.browser.interval), (20, 3))


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "decisions.db"
        self.client = Mock(model="test/model")

    def _data(self, *items):
        return RSSData(DAY.isoformat(), "20:00", {"source": list(items)})

    def _item(self, suffix, title="电网项目", summary="新增储能项目", published="2026-12-07T09:00:00Z"):
        return RSSItem(title, "source", url=f"https://example.org/{suffix}", published_at=published, summary=summary)

    def _admit(self, *items):
        batch = self._data(*items)
        stats = admit_articles(batch, self.client, RULES, ZONE.key, NOW, self.db)
        return batch, stats

    def test_only_publishes_ai_accepts_and_reuses_completed_judgments(self):
        self.client.chat.return_value = json.dumps({"items": [
            {"id": 0, "decision": "accept", "reason": "项目"},
            {"id": 1, "decision": "reject", "reason": "广告"},
            {"id": 2, "decision": "review", "reason": "证据有限"},
        ]})
        items = (
            self._item("today"), self._item("reject"), self._item("review"),
            self._item("today?utm_source=example"),
            self._item("old", published="2026-12-06T15:00:00Z"),
            self._item("no-date", published=""), self._item("off-topic", summary="货币市场"),
            self._item("no-summary", summary=""),
        )
        batch, stats = self._admit(*items)
        self.assertEqual([item.url for item in batch.items["source"]], ["https://example.org/today"])
        self.assertEqual((stats["today"], stats["candidates"], stats["reject"], stats["review"]), (6, 3, 1, 1))
        self.assertEqual(len(json.loads(self.client.chat.call_args.args[0][1]["content"])), 3)
        _, second = self._admit(*items)
        self.assertEqual(second["cache_hit"], 3)
        self.client.chat.assert_called_once()

    def test_failed_or_ambiguous_judgments_do_not_enter_storage(self):
        self.client.chat.side_effect = [
            TimeoutError(),
            json.dumps({"items": [
                {"id": 0, "decision": "accept", "reason": "项目"},
                {"id": 0, "decision": "reject", "reason": "广告"},
            ]}),
            json.dumps({"items": [{"id": 0, "decision": "accept", "reason": "项目"}]}),
        ]
        for _ in range(2):
            batch, stats = self._admit(self._item("candidate"))
            self.assertEqual(batch.items["source"], [])
            self.assertEqual(stats["model_pending"], 1)
        batch, _ = self._admit(self._item("candidate"))
        self.assertEqual(batch.get_total_count(), 1)


if __name__ == "__main__":
    unittest.main()
