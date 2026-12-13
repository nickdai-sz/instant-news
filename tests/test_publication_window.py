import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

from trendradar.core.publication_window import PublicationWindow
from trendradar.crawler.agent_browser import AgentBrowser
from trendradar.crawler.agent_browser.listing_window import publication_position
from trendradar.crawler.agent_browser.pagination import _standard_next_page
from trendradar.crawler.agent_browser.website import parse_article_with_reason
from trendradar.crawler.rss import RSSFeedConfig, RSSFetcher
from trendradar.crawler.rss.parser import ParsedRSSItem
from trendradar.crawler.search import WebSearchFetcher
from trendradar.crawler.search.base import SearchTopicConfig
from trendradar.storage.base import SearchItem


NOW = datetime(2026, 12, 12, 15, tzinfo=ZoneInfo("Asia/Shanghai"))


class PublicationWindowTests(unittest.TestCase):
    def test_one_day_is_exactly_twenty_four_hours_before_the_run(self):
        window = PublicationWindow.recent(1, NOW)
        for value in ("2026-12-11T07:00:00Z", "2026-12-11T15:00:00", "2026-12-12", "2026-12-12T15:00:00+08:00"):
            self.assertTrue(window.includes(value), value)
        for value in ("2026-12-11T06:59:59Z", "2026-12-11", "2026-12-12T15:00:01+08:00", "", "pending"):
            self.assertFalse(window.includes(value), value)

    def test_twenty_four_hours_spans_a_daylight_saving_transition(self):
        now = datetime(2026, 3, 8, 15, tzinfo=ZoneInfo("America/New_York"))
        window = PublicationWindow.recent(1, now)
        self.assertTrue(window.includes("2026-03-07T14:00:00-05:00"))
        self.assertFalse(window.includes("2026-03-07T13:59:59-05:00"))

    def test_listing_calendar_window_accepts_day_precision_today(self):
        calendar = PublicationWindow(NOW.replace(hour=0), NOW, NOW.tzinfo, date_only_by_calendar=True)
        self.assertEqual(publication_position("2026-12-12", calendar), "inside")
        self.assertEqual(publication_position("2026-12-12T16:00:00+08:00", calendar), "after")
        self.assertEqual(publication_position("2026-12-12", PublicationWindow.recent(1, NOW)), "uncertain")

    def test_rss_filters_before_applying_the_item_limit(self):
        feed = RSSFeedConfig("rss", "RSS", "https://example.org/feed", max_items=1, lookback_days=1)
        fetcher = RSSFetcher([feed])
        self.addCleanup(fetcher.session.close)
        candidates = [
            ParsedRSSItem("Too old", "https://example.org/old", "2026-12-11T14:59:59+08:00"),
            ParsedRSSItem("Recent", "https://example.org/recent", "2026-12-11T15:00:00+08:00", content="正文"),
        ]
        with patch.object(fetcher, "_fetch_rss", return_value=candidates):
            items, error = fetcher.fetch_feed(feed, now=NOW)
        self.assertIsNone(error)
        self.assertEqual([(item.title, item.content) for item in items], [("Recent", "正文")])

    def test_interrupted_rss_task_does_not_report_success(self):
        feed = RSSFeedConfig("rss", "RSS", "https://example.org/feed")
        fetcher = RSSFetcher([feed])
        with (
            patch.object(fetcher, "_fetch_rss", side_effect=KeyboardInterrupt),
            patch.object(fetcher.session, "close") as close,
            patch("trendradar.crawler.rss.fetcher.report_task") as report,
            self.assertRaises(KeyboardInterrupt),
        ):
            fetcher.fetch_all()
        close.assert_called_once_with()
        report.assert_called_once_with("rss", "rss", "RSS", "running", phase="rss")

    def test_browser_waits_for_the_article_links_when_navigation_is_already_present(self):
        base = "https://example.org"
        feed = RSSFeedConfig("site", "Site", base + "/news", kind="website")
        browser = AgentBrowser("agent-browser", default_timezone="Asia/Shanghai")
        navigation = '<a href="/annual/old">往期年度报告</a>'
        entry = '<a href="/news/recent">栏目发布的近期文章</a>'
        pages = {
            feed.url: navigation,
            base + "/annual/old": '<meta name="datePublished" content="2026-11-01"><main><h1>往期报告</h1></main>',
            base + "/news/recent": '<meta name="datePublished" content="2026-12-12 08:00:00"><main><h1>近期文章</h1><p>正文</p></main>',
        }
        with patch.object(browser, "_page", side_effect=lambda url: (url, pages[url])), patch.object(
            browser, "_new_detail_browser", return_value=browser,
        ), patch.object(
            browser, "_listing_page", return_value={"url": feed.url, "html": navigation},
        ), patch.object(
            browser, "_listing_snapshot", side_effect=[
                {"url": feed.url, "html": navigation}, {"url": feed.url, "html": navigation + entry},
            ],
        ), patch("trendradar.crawler.agent_browser.website_collection.time.sleep"):
            articles = browser.fetch(feed, window=PublicationWindow.recent(1, NOW))
        self.assertEqual([(item.url, item.content) for item in articles], [(base + "/news/recent", "正文")])

    def test_regular_collection_follows_a_real_next_page_and_deduplicates_links(self):
        base = "https://example.org"
        feed = RSSFeedConfig("site", "Site", base + "/news/", kind="website")
        fetcher = RSSFetcher([feed])
        self.addCleanup(fetcher.session.close)
        first_url, second_url = base + "/news/one", base + "/news/two"
        next_url = feed.url + "?page=2"
        first = {
            "url": feed.url, "html": '<a href="/news/one">First notice</a>',
            "entries": [{
                "id": 1, "kind": "element", "href": next_url, "selector": "", "label": "",
                "enabled": True, "rel": "next", "current": "", "group": [], "markup": "link",
            }],
        }
        second = {
            "url": next_url, "html": '<a href="/news/one">First notice</a><a href="/news/two">Second notice</a>',
        }

        def detail(url):
            title = "First notice" if url == first_url else "Second notice"
            return url, f'<meta name="PubDate" content="2026-12-12 08:00:00"><article><h1>{title}</h1><p>Full notice content with a usable summary for testing.</p></article>'

        browser = fetcher.browser
        with (
            patch.object(browser, "_listing_page", return_value=first),
            patch.object(browser, "_listing_snapshot", return_value=second),
            patch.object(browser, "_navigate") as navigate,
            patch.object(browser, "_page", side_effect=detail) as article_page,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)
        navigate.assert_called_once_with(next_url)
        self.assertEqual([call.args[0] for call in article_page.call_args_list], [first_url, second_url])
        self.assertEqual([item.url for item in items], [first_url, second_url])
        self.assertIsNone(error)

    def test_manual_collection_reports_both_pages_and_terminal_counts(self):
        base = "https://example.org"
        feed = RSSFeedConfig("site", "官网", base + "/news", kind="website", lookback_days=1)
        fetcher = RSSFetcher([feed])
        next_url = feed.url + "?page=2"
        first = {
            "url": feed.url, "html": "", "articles_scoped": True,
            "articles": [{"url": base + "/a", "title": "A", "published": NOW.isoformat()}],
            "entries": [{
                "id": 1, "kind": "element", "href": next_url, "selector": "", "label": "",
                "enabled": True, "rel": "next", "current": "", "group": [], "markup": "link",
            }],
        }
        second = {
            "url": next_url, "html": "", "articles_scoped": True,
            "articles": [{"url": base + "/b", "title": "B", "published": NOW.isoformat()}],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.jsonl"
            with (
                patch.dict("os.environ", {"TRENDRADAR_COLLECTION_PROGRESS": str(path)}),
                patch("trendradar.crawler.rss.fetcher.get_configured_time", return_value=NOW),
                patch.object(fetcher.browser, "_listing_page", return_value=first),
                patch.object(fetcher.browser, "_listing_snapshot", return_value=second),
                patch.object(fetcher.browser, "_navigate") as navigate,
            ):
                data = fetcher.fetch_all()
            events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        navigate.assert_called_once_with(next_url)
        self.assertEqual(events[0]["state"], "running")
        self.assertEqual(events[0]["phase"], "opening")
        self.assertEqual([event["pages"] for event in events if "pages" in event], [1, 2])
        self.assertEqual((events[-1]["state"], events[-1]["items"]), ("finished", 2))
        self.assertEqual([item.url for item in data.items[feed.id]], [base + "/a", base + "/b"])

    def test_unavailable_new_page_keeps_already_fetched_articles_and_reports_incomplete(self):
        base = "https://example.org"
        feed = RSSFeedConfig("site", "Site", base + "/news/", kind="website")
        fetcher = RSSFetcher([feed])
        self.addCleanup(fetcher.session.close)
        page = {
            "url": feed.url, "html": '<a href="/news/one">First notice</a>',
            "entries": [{
                "id": 1, "kind": "element", "href": "", "selector": "#next", "label": "下一页",
                "enabled": True, "rel": "", "current": "", "group": [], "markup": "button",
            }],
        }
        article = '<meta name="PubDate" content="2026-12-12 08:00:00"><article><h1>First notice</h1><p>Full notice content with a usable summary for testing.</p></article>'
        browser = fetcher.browser
        with (
            patch.object(browser, "_listing_page", return_value=page),
            patch.object(browser, "_listing_snapshot", return_value=page),
            patch.object(browser, "_page", return_value=(base + "/news/one", article)),
            patch.object(browser, "_run") as run,
            patch("trendradar.crawler.agent_browser.website_collection.time.sleep"),
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)
        self.assertEqual(run.call_args_list, [call("scrollintoview", "#next"), call("click", "#next")])
        self.assertEqual([item.url for item in items], [base + "/news/one"])
        self.assertEqual(error, "翻页后未发现新文章链接")

    def test_pagination_uses_the_next_number_in_the_same_pager(self):
        def control(identifier, label, *, group, current="", enabled=True):
            return {
                "id": identifier, "kind": "element", "href": "", "selector": f"#{identifier}",
                "label": label, "enabled": enabled, "rel": "", "current": current,
                "group": [group], "markup": "button",
            }

        current = control(1, "1", group=3, current="page", enabled=False)
        next_number = control(2, "2", group=3)
        unrelated = control(3, "2", group=7)
        action, ambiguous = _standard_next_page({"entries": [current, unrelated, next_number]})
        self.assertEqual(action, (next_number,))
        self.assertFalse(ambiguous)

    def test_pagination_prefers_a_verified_ajax_page_number_form(self):
        def control(identifier, label, markup, *, kind="element", enabled=True):
            return {
                "id": identifier, "kind": kind, "href": "javascript:;" if markup.startswith("a ") else "",
                "selector": f"#{identifier}", "label": label, "enabled": enabled, "rel": "",
                "current": "", "group": [3], "markup": markup,
            }

        current = control(1, "1", "span current", enabled=False)
        next_number = control(2, "2", "a page-number")
        next_link = control(3, "下一页", "a next-link")
        page_input = control(4, "", "input page-input", kind="input")
        submit = control(5, "确定", "button page-submit")
        action, ambiguous = _standard_next_page({
            "entries": [current, next_number, next_link, page_input, submit],
            "groups": [{"id": 3, "markup": "nav pagination"}],
        })
        self.assertEqual(action, (page_input, submit, 2))
        self.assertFalse(ambiguous)

    def test_pagination_does_not_follow_a_disabled_next_control(self):
        next_control = {
            "id": 1, "kind": "element", "href": "", "selector": "#next",
            "label": "下一页", "enabled": False, "rel": "", "current": "",
            "group": [3], "markup": "button",
        }
        self.assertEqual(_standard_next_page({
            "entries": [next_control], "groups": [{"id": 3, "markup": "nav pagination"}],
        }), (None, False))

    def test_browser_uses_declared_publication_date_before_generated_page_metadata(self):
        html = """<meta name="PubDate" content="2026-12-12 08:00:00">
        <table><tr><th>发文日期</th><td>2026年12月10日</td></tr></table>
        <article><h1>发布标题</h1><p>发布正文</p></article>"""
        item, error = parse_article_with_reason(html, "https://example.org/notice", "Asia/Shanghai", require_summary=False)
        self.assertEqual(error, "")
        self.assertEqual(item.published_at, "2026-12-10")
        self.assertFalse(PublicationWindow.recent(1, NOW).includes(item.published_at))

    def test_search_applies_the_absolute_cutoff_before_merging_results(self):
        topic = SearchTopicConfig("policy", "Policy", ["first", "second"], lookback_days=1)
        fetcher = WebSearchFetcher({"REQUEST_INTERVAL": 0}, [topic], global_exclude_words=["政策"], global_exclude_sites=["example.org"])
        provider = Mock(validate_config=Mock(return_value=(True, "")))
        provider.search.side_effect = [
            [SearchItem("过期", topic.id, topic.name, url="https://example.org/1", published_at="2026-12-11T06:59:59Z", score=1)],
            [SearchItem("政策", topic.id, topic.name, url="https://example.org/1", published_at="2026-12-11T07:00:00Z", score=0.1)],
        ]
        with patch.object(fetcher, "_get_provider", return_value=provider), patch(
            "trendradar.crawler.search.fetcher.get_configured_time", return_value=NOW,
        ):
            result = fetcher.fetch_all()
        self.assertEqual([item.title for item in result.items[topic.id]], ["政策"])
        self.assertEqual(str(provider.search.call_args.kwargs["published_from"]), "2026-12-11")
        self.assertIsNone(provider.search.call_args.kwargs["exclude_sites"])
