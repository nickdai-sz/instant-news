import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from trendradar.core.visit_budget import count_visit
from trendradar.crawler.rss.fetcher import RSSFeedConfig, RSSFetcher


NOW = datetime(2026, 12, 13, 1, 4, tzinfo=ZoneInfo("Asia/Shanghai"))
BASE = "https://www.csrc.gov.cn"
LISTING_URL = BASE + "/shandong/c104218/zfxxgk_zdgk.shtml?channelid=example"


def article(number, published, title=None):
    return {
        "url": BASE + f"/shandong/c104218/{number}/content.shtml",
        "title": title or f"公告 {number}",
        "published": published,
        "pinned": False,
    }


def listing(page, items, *, has_next):
    url = LISTING_URL if page == 1 else LISTING_URL + f"&page={page}"
    entries = []
    if has_next:
        entries = [{
            "id": 1, "kind": "element", "href": LISTING_URL + f"&page={page + 1}",
            "selector": "", "label": "", "enabled": True, "rel": "next",
            "current": "", "group": [], "markup": "link",
        }]
    return {"url": url, "html": "", "entries": entries, "articles": items, "articles_scoped": True}


class ListingTraversalTests(unittest.TestCase):
    def fetcher(self, **settings):
        feed = RSSFeedConfig(
            "notice", "监管措施", LISTING_URL, kind="website", lookback_days=60,
            **settings,
        )
        fetcher = RSSFetcher([feed], timezone="Asia/Shanghai")
        self.addCleanup(fetcher.session.close)
        return fetcher, feed

    def test_descending_date_only_listing_stops_after_crossing_window(self):
        fetcher, feed = self.fetcher(
            listing_item_selector="#codeId_list table tbody tr", listing_date_selector=".date",
            listing_newest_first=True,
        )
        first = [
            article("c7676250", "2026-12-09"),
            article("c7676148", "2026-12-04"),
            article("c7669261", "2026-11-06"),
            article("c7669258", "2026-11-06"),
            article("c7669683", "2026-11-04"),
            article("c7667652", "2026-10-30"),
            article("c7666105", "2026-10-22"),
            article("c7666103", "2026-10-22"),
            article("c7666101", "2026-10-22"),
            article("c7664863", "2026-10-15"),
        ]
        second = [
            article("c7664861", "2026-10-15", "关于对北京立友采取出具警示函措施的决定"),
            article("c7663291", "2026-10-09"),
            article("c7661159", "2026-09-24"),
        ]
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=listing(1, first, has_next=True)),
            patch.object(fetcher.browser, "_listing_snapshot", side_effect=[listing(2, second, has_next=True)]),
            patch.object(fetcher.browser, "_navigate") as advance,
            patch.object(fetcher.browser, "_new_detail_browser") as details,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        details.assert_not_called()
        self.assertEqual([item.url for item in items], [row["url"] for row in first + second[:1]])
        self.assertEqual(items[-1].published_at, "2026-10-15")
        self.assertEqual(items[-1].title, second[0]["title"])
        self.assertEqual(fetcher.browser.listing_stop_reason, "window_covered")
        self.assertIsNone(error)

    def test_unknown_order_continues_after_page_with_only_older_articles(self):
        fetcher, feed = self.fetcher()
        old = article("c7663291", "2026-10-09")
        recent = article("c7664863", "2026-10-15")
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=listing(1, [old], has_next=True)),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=listing(2, [recent], has_next=False)),
            patch.object(fetcher.browser, "_navigate") as advance,
            patch.object(fetcher.browser, "_new_detail_browser") as details,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        details.assert_not_called()
        self.assertEqual([item.url for item in items], [recent["url"]])
        self.assertEqual(fetcher.browser.listing_stop_reason, "listing_exhausted")
        self.assertIsNone(error)

    def test_boundary_day_uses_detail_publication_metadata_in_separate_browser(self):
        fetcher, feed = self.fetcher()
        today = article("c7664861", "2026-10-14", "边界日期的公告")
        older = article("c7663291", "2026-10-09")
        details = Mock()
        details._page.return_value = (
            today["url"],
            '<meta name="PubDate" content="2026-10-14 16:56:37">'
            '<article><h1>边界日期的公告</h1><table><tr><th>发文日期</th>'
            '<td>2026-10-13</td></tr></table><p>这是公告正文。</p></article>',
        )
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=listing(1, [today], has_next=True)),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=listing(2, [older], has_next=False)),
            patch.object(fetcher.browser, "_navigate") as advance,
            patch.object(fetcher.browser, "_new_detail_browser", return_value=details),
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        details._page.assert_called_once_with(today["url"])
        details.close.assert_called_once_with()
        advance.assert_called_once_with(LISTING_URL + "&page=2")
        self.assertEqual([(item.url, item.published_at) for item in items], [
            (today["url"], "2026-10-14T16:56:37+08:00"),
        ])
        self.assertIsNone(error)

    def test_repeated_page_keeps_partial_results(self):
        fetcher, feed = self.fetcher()
        recent = article("c7664863", "2026-10-15")
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=listing(1, [recent], has_next=True)),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=listing(2, [recent], has_next=True)),
            patch.object(fetcher.browser, "_navigate") as advance,
            patch("trendradar.crawler.rss.browser.time.sleep"),
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        self.assertEqual([item.url for item in items], [recent["url"]])
        self.assertEqual(fetcher.browser.listing_stop_reason, "listing_error")
        self.assertEqual(error, "翻页后未发现新文章链接")

    def test_visit_limit_keeps_partial_results(self):
        fetcher, feed = self.fetcher(max_visits=1)
        recent = article("c7664863", "2026-10-15")

        def open_listing(_url):
            count_visit()
            return listing(1, [recent], has_next=True)

        with (
            patch.object(fetcher.browser, "_listing_page", side_effect=open_listing),
            patch.object(fetcher.browser, "_navigate", side_effect=lambda _url: count_visit()) as advance,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        self.assertEqual([item.url for item in items], [recent["url"]])
        self.assertEqual(fetcher.browser.listing_stop_reason, "visit_limit")
        self.assertIn("访问", error)
        self.assertTrue(fetcher.visit_stats[("website", feed.id)]["limit_reached"])
