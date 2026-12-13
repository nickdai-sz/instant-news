import subprocess
import sys
import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from trendradar.core.publication_window import PublicationWindow
from trendradar.core.visit_budget import VisitBudget, count_visit
from trendradar.crawler.agent_browser import BrowserError, WebsiteCollector
from trendradar.crawler.source import FeedConfig


ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 12, 15, tzinfo=ZONE)
WINDOW = PublicationWindow.recent(1, NOW)


def next_link(url, *, enabled=True, group=(1,)):
    return {
        "id": 1, "kind": "element", "href": url, "selector": "#next",
        "label": "下一页", "enabled": enabled, "rel": "next",
        "current": "", "group": list(group), "markup": "a next",
    }


class FakeBrowser:
    def __init__(self, pages, details=None):
        self.pages = dict(pages)
        self.details = dict(details or {})
        self.opened = []
        self.detail_opened = []
        self.last_navigation = {}

    def _open_page(self, url, *, include_controls=False):
        count_visit()
        if include_controls:
            self.opened.append(url)
            return self.pages[url]
        self.detail_opened.append(url)
        return self.details[url]

    def _read_current(self, host, *, include_controls=False):
        return self.pages[self.opened[-1]]

    def _pace_navigation(self, host):
        pass

    def _new_detail_browser(self):
        return self

    def close(self):
        pass


class ListingTraversalTests(unittest.TestCase):
    def test_agent_browser_and_rss_only_collection_are_independent(self):
        agent_browser_script = (
            "import sys\n"
            "from trendradar.crawler.agent_browser import AgentBrowser, WebsiteCollector\n"
            "assert AgentBrowser and WebsiteCollector\n"
            'assert "trendradar.crawler.rss" not in sys.modules\n'
        )
        rss_script = (
            "import sys\n"
            "from trendradar.crawler.rss import RSSFeedConfig, RSSFetcher\n"
            'fetcher = RSSFetcher([RSSFeedConfig("rss", "RSS", "https://example.org/feed.xml")])\n'
            "fetcher.session.close()\n"
            'assert "trendradar.crawler.agent_browser" not in sys.modules\n'
        )
        for script in (agent_browser_script, rss_script):
            result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_extracts_from_crawl4ai_tables_and_stops_when_window_covered(self):
        base = "https://example.org"
        page1_url = base + "/notices/"
        page2_url = base + "/notices/?page=2"
        page1 = {
            "url": page1_url,
            "tables": [{"rows": [
                ["最新处罚决定", "2026-12-12"],
                ["较早处罚决定", "2026-12-10"],
            ]}],
            "links": {"internal": [
                {"href": "/notices/1", "text": "最新处罚决定"},
                {"href": "/notices/2", "text": "较早处罚决定"},
            ]},
            "entries": [next_link(page2_url)],
            "groups": [{"id": 1, "markup": "nav pagination", "text": "1 2"}],
        }
        page2 = {
            "url": page2_url,
            "tables": [{"rows": [["更早决定", "2026-12-01"]]}],
            "links": {"internal": [{"href": "/notices/3", "text": "更早决定"}]},
        }
        details = {
            base + "/notices/1": {
                "url": base + "/notices/1", "title": "最新处罚决定",
                "metadata": {"datePublished": "2026-12-12T10:00:00+08:00"},
                "markdown": "决定书正文内容一",
            },
            base + "/notices/2": {
                "url": base + "/notices/2", "title": "昨日处罚决定",
                "metadata": {"datePublished": "2026-12-11T09:00:00+08:00"},
                "markdown": "决定书正文内容二",
            },
        }
        browser = FakeBrowser({page1_url: page1, page2_url: page2}, details)
        feed = FeedConfig(
            "site", "Site", page1_url, kind="website",
            listing_newest_first=True, automatic_listing=True, extract_website_content=True,
        )
        collector = WebsiteCollector(browser, default_timezone="Asia/Shanghai")
        articles = collector.fetch(feed, window=WINDOW)
        self.assertEqual([(a.url, a.content) for a in articles], [(base + "/notices/1", "决定书正文内容一")])
        self.assertEqual(browser.opened, [page1_url])
        self.assertEqual(collector.status.stop_reason, "window_covered")

    def test_extracts_from_markdown_and_saves_pdf_documents_without_opening_them(self):
        base = "https://example.org"
        page1_url = base + "/releases/"
        pdf_url = "https://files.example.net/report.pdf"
        page1 = {
            "url": page1_url,
            "raw_markdown": f"- [年度报告 PDF]({pdf_url}) 2026-12-12\n- [网页公告]({base}/releases/1) 2026-12-12",
            "entries": [next_link("", enabled=False)],
            "groups": [{"id": 1, "markup": "nav pagination", "text": "共 1 页"}],
        }
        details = {
            base + "/releases/1": {
                "url": base + "/releases/1", "title": "网页公告",
                "metadata": {"datePublished": "2026-12-12T10:00:00+08:00"},
                "markdown": "公告正文",
            },
        }
        browser = FakeBrowser({page1_url: page1}, details)
        feed = FeedConfig("site", "Site", page1_url, kind="website", automatic_listing=True, extract_website_content=True)
        collector = WebsiteCollector(browser, default_timezone="Asia/Shanghai")
        articles = collector.fetch(feed, window=WINDOW)
        self.assertEqual([a.url for a in articles], [pdf_url, base + "/releases/1"])
        self.assertEqual(browser.detail_opened, [base + "/releases/1"])
        self.assertTrue(collector.status.exhausted)

    def test_uses_llm_deciders_for_listing_and_detail_when_structured_extraction_is_empty(self):
        base = "https://example.org"
        page1_url = base + "/custom/"
        page1 = {
            "url": page1_url,
            "raw_markdown": "非标准布局内容",
            "entries": [],
        }
        details = {
            base + "/custom/1": {
                "url": base + "/custom/1", "title": "",
                "metadata": {},
                "markdown": "某监管机构发布了一份重要通知，正文很长很完整。",
            },
        }
        listing_decider = Mock(return_value=[{"title": "重要通知", "url": base + "/custom/1", "published": ""}])
        detail_decider = Mock(return_value={
            "article": True, "title": "重要通知", "published_at": "2026-12-12T09:30:00+08:00", "author": "监管局",
        })
        browser = FakeBrowser({page1_url: page1}, details)
        feed = FeedConfig("site", "Site", page1_url, kind="website", automatic_listing=True, extract_website_content=True)
        collector = WebsiteCollector(
            browser, default_timezone="Asia/Shanghai",
            listing_decider=listing_decider, detail_decider=detail_decider,
        )
        with patch("trendradar.crawler.agent_browser.website_collection.time.sleep"):
            articles = collector.fetch(feed, window=WINDOW)
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0].title, "重要通知")
        self.assertEqual(articles[0].published_at, "2026-12-12T09:30:00+08:00")
        self.assertEqual(articles[0].author, "监管局")
        self.assertIn("重要通知", articles[0].content)
        listing_decider.assert_called_once()
        detail_decider.assert_called_once()

    def test_visit_limit_keeps_partial_results(self):
        base = "https://example.org"
        page1_url = base + "/news/"
        page2_url = base + "/news/?page=2"
        page1 = {
            "url": page1_url,
            "articles": [{"title": "第一条", "url": base + "/news/1", "published": "2026-12-12T10:00:00+08:00"}],
            "entries": [next_link(page2_url)],
            "groups": [{"id": 1, "markup": "nav pagination", "text": "1 2"}],
        }
        browser = FakeBrowser({page1_url: page1, page2_url: {"url": page2_url, "articles": []}})
        feed = FeedConfig("site", "Site", page1_url, kind="website", automatic_listing=True)
        collector = WebsiteCollector(browser, default_timezone="Asia/Shanghai")
        with VisitBudget(1).activate():
            articles = collector.fetch(feed, window=WINDOW)
        self.assertEqual([a.url for a in articles], [base + "/news/1"])
        self.assertEqual(collector.status.stop_reason, "visit_limit")

    def test_inferred_descending_order_stops_after_strictly_older_page(self):
        base = "https://example.org"
        p1, p2, p3 = base + "/n/1", base + "/n/2", base + "/n/3"
        pages = {
            p1: {
                "url": p1,
                "articles": [
                    {"title": "A", "url": base + "/a", "published": "2026-12-12T10:00:00+08:00"},
                    {"title": "B", "url": base + "/b", "published": "2026-12-12T08:00:00+08:00"},
                ],
                "entries": [next_link(p2)],
                "groups": [{"id": 1, "markup": "nav pagination", "text": "1 2 3"}],
            },
            p2: {
                "url": p2,
                "articles": [
                    {"title": "C", "url": base + "/c", "published": "2026-12-09T10:00:00+08:00"},
                    {"title": "D", "url": base + "/d", "published": "2026-12-08T10:00:00+08:00"},
                ],
                "entries": [next_link(p3)],
                "groups": [{"id": 1, "markup": "nav pagination", "text": "1 2 3"}],
            },
        }
        browser = FakeBrowser(pages)
        feed = FeedConfig("site", "Site", p1, kind="website", automatic_listing=True, infer_listing_order=True)
        collector = WebsiteCollector(browser, default_timezone="Asia/Shanghai")
        articles = collector.fetch(feed, window=WINDOW)
        self.assertEqual([a.url for a in articles], [base + "/a", base + "/b"])
        self.assertEqual(browser.opened, [p1, p2])
        self.assertEqual(collector.status.stop_reason, "window_covered_inferred")

    def test_single_stray_markdown_match_falls_back_to_llm_listing_extractor(self):
        from urllib.parse import urlsplit
        from trendradar.crawler.agent_browser.extraction import extract_listing_records

        base = "https://example.org"
        page = {
            "url": base + "/news/",
            "raw_markdown": f"- [网站改版通知]({base}/banner) 2020-01-01\n- [公告一]({base}/news/1)\n- [公告二]({base}/news/2)",
        }
        llm = Mock(return_value=[
            {"title": "公告一", "url": base + "/news/1", "published": "2026-12-12"},
            {"title": "公告二", "url": base + "/news/2", "published": "2026-12-11"},
        ])
        feed = FeedConfig("site", "Site", page["url"], kind="website", automatic_listing=True)
        rows, scoped = extract_listing_records(page, urlsplit(page["url"]), feed, listing_decider=llm)
        self.assertTrue(scoped)
        self.assertEqual(list(rows.keys()), [base + "/news/1", base + "/news/2"])
        llm.assert_called_once_with(page)

    def test_multiline_card_fast_path_extracts_without_llm(self):
        from urllib.parse import urlsplit
        from trendradar.crawler.agent_browser.extraction import extract_listing_records

        base = "https://finance.example.com"
        page = {
            "url": base + "/a/ccjdd.html",
            "raw_markdown": (
                f"  * [![](https://img.example.com/1.jpg)]({base}/a/1.html)\n"
                f"[国投策略：2027 新杠铃的开端]({base}/a/1.html)\n"
                "摘要内容...\n"
                "2026年12月13日 20:30\n"
                f"  * [![](https://img.example.com/2.jpg)]({base}/a/2.html)\n"
                f"[华安策略：风险偏好有望迎来修复]({base}/a/2.html)\n"
                "摘要内容二...\n"
                "2026年12月13日 20:00\n"
            ),
        }
        llm = Mock()
        feed = FeedConfig("site", "Site", page["url"], kind="website", automatic_listing=True)
        rows, scoped = extract_listing_records(page, urlsplit(page["url"]), feed, listing_decider=llm)
        self.assertTrue(scoped)
        self.assertEqual(list(rows.keys()), [base + "/a/1.html", base + "/a/2.html"])
        self.assertEqual(rows[base + "/a/1.html"][1], "2026年12月13日 20:30")
        llm.assert_not_called()

    def test_channel_time_limit_stops_cleanly_and_keeps_collected_articles(self):
        base = "https://example.org"
        p1, p2 = base + "/n/1", base + "/n/2"
        pages = {
            p1: {
                "url": p1,
                "articles": [{"title": "第一条", "url": base + "/a", "published": "2026-12-12T10:00:00+08:00"}],
                "entries": [next_link(p2)],
                "groups": [{"id": 1, "markup": "nav pagination", "text": "1 2"}],
            },
            p2: {
                "url": p2,
                "articles": [{"title": "第二条", "url": base + "/b", "published": "2026-12-12T09:00:00+08:00"}],
            },
        }
        browser = FakeBrowser(pages)
        feed = FeedConfig("site", "Site", p1, kind="website", automatic_listing=True)
        collector = WebsiteCollector(browser, default_timezone="Asia/Shanghai", channel_timeout=300)
        # First monotonic() sets deadline = 0 + 300; second check (before page 1) is 10; third check (before advance) is 305.
        with patch("trendradar.crawler.agent_browser.website_collection.time.monotonic", side_effect=[0.0, 10.0, 305.0]):
            articles = collector.fetch(feed, window=WINDOW)
        self.assertEqual([a.url for a in articles], [base + "/a"])
        self.assertEqual(collector.status.stop_reason, "time_limit")
        self.assertIn("5 分钟", collector.status.error)


if __name__ == "__main__":
    unittest.main()
