import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import ANY, Mock, call, patch
from zoneinfo import ZoneInfo

from trendradar.core.publication_window import PublicationWindow
from trendradar.core.visit_budget import count_visit
from trendradar.crawler.agent_browser import BrowserError, WebsiteCollector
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


def semantic_listing(page, items, *, last=False, descending=False):
    result = listing(page, items, has_next=True)
    result["article_scope"] = "semantic"
    result["publication_descending"] = descending
    if last:
        result["entries"][0].update(href="", enabled=False)
    return result


class ListingTraversalTests(unittest.TestCase):
    def test_agent_browser_and_rss_only_collection_are_independent(self):
        agent_browser_script = """
import sys
from trendradar.crawler.agent_browser import AgentBrowser, WebsiteCollector
from trendradar.crawler.agent_browser.archive import collect_archive

assert "feedparser" not in sys.modules
assert "trendradar.crawler.rss" not in sys.modules
"""
        rss_script = """
import sys
from trendradar.crawler.rss import RSSFeedConfig, RSSFetcher

fetcher = RSSFetcher([RSSFeedConfig("feed", "Feed", "https://example.org/feed.xml", kind="rss")])
fetcher.session.close()
assert fetcher.browser is None
assert "trendradar.crawler.agent_browser" not in sys.modules
"""
        for script in (agent_browser_script, rss_script):
            with self.subTest(script=script):
                result = subprocess.run(
                    [sys.executable, "-B", "-c", script],
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def fetcher(self, **settings):
        feed = RSSFeedConfig(
            "notice", "监管措施", LISTING_URL, kind="website", lookback_days=60,
            **settings,
        )
        fetcher = RSSFetcher([feed], timezone="Asia/Shanghai")
        self.addCleanup(fetcher.session.close)
        return fetcher, feed

    def test_collector_can_retry_with_the_same_driver_without_reusing_listing_status(self):
        feed = RSSFeedConfig("notice", "监管措施", LISTING_URL, kind="website", lookback_days=60)
        browser = Mock()
        collector = WebsiteCollector(browser, default_timezone="Asia/Shanghai")
        row = article("c7676250", "2026-12-09")
        browser._listing_page.side_effect = [
            listing(1, [row], has_next=True),
            listing(1, [row], has_next=False),
        ]
        browser._navigate.side_effect = BrowserError("翻页请求失败")
        window = PublicationWindow.recent(feed.lookback_days, NOW)

        self.assertEqual([item.url for item in collector.fetch(feed, window=window)], [row["url"]])
        self.assertEqual(collector.status.error, "翻页请求失败")
        self.assertEqual(collector.status.stop_reason, "listing_error")

        self.assertEqual([item.url for item in collector.fetch(feed, window=window)], [row["url"]])
        self.assertIsNone(collector.status.error)
        self.assertEqual(collector.status.stop_reason, "listing_exhausted")
        self.assertEqual((collector.status.pages, collector.status.links), (1, 1))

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

    def test_catalog_website_uses_semantic_listing_and_keeps_titles_without_keyword_rules(self):
        feed = RSSFeedConfig.from_channel({
            "id": "site", "name": "Site", "url": LISTING_URL, "kind": "website",
            "listing_item_selector": ".previous-template", "listing_title_pattern": "行政处罚决定",
        }, default_lookback_days=60)
        fetcher = RSSFetcher([feed], timezone="Asia/Shanghai")
        self.addCleanup(fetcher.session.close)
        row = article("notice", "2026-12-01", "招股说明书")
        page = {
            **listing(1, [row], has_next=False), "article_scope": "semantic", "entries": [{
                "id": 1, "kind": "element", "href": "", "selector": ".next",
                "label": "下一页", "enabled": False, "rel": "next", "group": [], "current": "", "markup": "button",
            }],
        }
        with patch.object(fetcher.browser, "_listing_page", return_value=page):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        self.assertFalse(feed.listing_item_selector)
        self.assertFalse(feed.listing_title_pattern)
        self.assertEqual([item.title for item in items], ["招股说明书"])
        self.assertEqual(fetcher.browser.listing_stop_reason, "listing_exhausted")
        self.assertIsNone(error)

    def test_generic_listing_saves_documents_without_visiting_and_reports_unconfirmed_end(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        file_url = "http://documents.example.org/filing.pdf"
        row = {**article("filing", "2026-10-14", "文件"), "url": file_url}
        page = {**listing(1, [row], has_next=False), "article_scope": "semantic"}
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=page),
            patch.object(fetcher.browser, "_new_detail_browser") as detail,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        self.assertEqual([(item.url, item.published_at) for item in items], [(file_url, "2026-10-14")])
        detail.assert_not_called()
        self.assertEqual(fetcher.browser.listing_stop_reason, "listing_end_unconfirmed")
        self.assertIn("无法确认", error)

    def test_generic_pagination_checks_later_pages_when_sort_order_is_unknown(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        early = article("older", "2026-09-10")
        recent = article("recent", "2026-12-05")
        first = {**listing(1, [early], has_next=True), "article_scope": "semantic"}
        second = {**listing(2, [recent], has_next=False), "article_scope": "semantic"}
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=first),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=second),
            patch.object(fetcher.browser, "_navigate") as advance,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        self.assertEqual([item.url for item in items], [recent["url"]])
        self.assertEqual(fetcher.browser.listing_pages, 2)
        self.assertEqual(error, "无法确认发布列表已读完")

    def test_generic_listing_stops_after_a_strictly_older_page_and_saves_visits(self):
        fetcher, feed = self.fetcher(automatic_listing=True, max_visits=3)
        pinned = {**article("pinned", "2026-09-01"), "pinned": True}
        recent = article("recent", "2026-12-05")
        boundary = {**article("filing", "2026-10-14"), "url": "https://files.example.org/boundary.pdf"}
        first = semantic_listing(1, [pinned, recent, boundary])
        second = semantic_listing(2, [pinned, article("older", "2026-10-13"), article("oldest", "2026-10-12")])

        def open_listing(_url):
            count_visit()
            return first

        with (
            patch.object(fetcher.browser, "_listing_page", side_effect=open_listing),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=second),
            patch.object(fetcher.browser, "_navigate", side_effect=lambda _url: count_visit()) as advance,
            patch.object(fetcher.browser, "_new_detail_browser") as details,
            patch("trendradar.crawler.rss.fetcher.report_task") as progress,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        details.assert_not_called()
        self.assertEqual(fetcher.visit_stats[("website", feed.id)]["visits"], 2)
        self.assertEqual([item.url for item in items], [recent["url"], boundary["url"]])
        self.assertEqual(fetcher.browser.listing_stop_reason, "window_covered_inferred")
        self.assertFalse(fetcher.browser.listing_exhausted)
        self.assertEqual(progress.call_args.kwargs["stop_reason"], "window_covered_inferred")
        self.assertIsNone(error)

    def test_generic_listing_can_require_confirmation_without_disabling_structure_detection(self):
        fetcher, feed = self.fetcher(automatic_listing=True, infer_listing_order=False)
        latest = article("recent", "2026-12-05")
        first = semantic_listing(1, [latest, article("older", "2026-10-13")])
        second = semantic_listing(2, [article("old", "2026-10-12"), article("oldest", "2026-10-11")])
        last = semantic_listing(3, [article("late", "2026-12-01")], last=True)
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=first),
            patch.object(fetcher.browser, "_listing_snapshot", side_effect=[second, last]),
            patch.object(fetcher.browser, "_navigate") as advance,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        self.assertEqual(advance.call_count, 2)
        self.assertEqual([item.published_at for item in items], ["2026-12-05", "2026-12-01"])
        self.assertEqual(fetcher.browser.listing_stop_reason, "listing_exhausted")
        self.assertIsNone(error)

    def test_generic_listing_with_declared_order_keeps_boundary_day_documents_on_next_page(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        recent = article("recent", "2026-12-05")
        early_on_boundary_day = article("early", "2026-10-14T00:01:00+08:00")
        boundary = {**article("filing", "2026-10-14"), "url": "https://files.example.org/boundary.pdf"}
        first = semantic_listing(1, [recent, early_on_boundary_day], descending=True)
        second = semantic_listing(2, [boundary, article("older", "2026-10-13")], descending=True)
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=first),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=second),
            patch.object(fetcher.browser, "_navigate") as advance,
            patch.object(fetcher.browser, "_new_detail_browser") as details,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        details.assert_not_called()
        self.assertEqual([item.url for item in items], [recent["url"], boundary["url"]])
        self.assertEqual(fetcher.browser.listing_stop_reason, "window_covered")
        self.assertIsNone(error)

    def test_generic_listing_continues_after_disordered_or_undated_rows(self):
        recent = article("recent", "2026-12-05")
        late_listing_row = article("late-listing-row", "2026-12-01")
        for problem, first_rows in (
            ("reversed", [recent, article("older-than-page-two", "2026-09-01")]),
            ("undated", [recent, article("undated", ""), article("older", "2026-10-09")]),
        ):
            with self.subTest(problem=problem):
                fetcher, feed = self.fetcher(automatic_listing=True)
                first = semantic_listing(1, first_rows)
                second = semantic_listing(2, [article("old", "2026-10-08"), article("older-still", "2026-10-07")])
                third = semantic_listing(3, [late_listing_row], last=True)
                with (
                    patch.object(fetcher.browser, "_listing_page", return_value=first),
                    patch.object(fetcher.browser, "_listing_snapshot", side_effect=[second, third]),
                    patch.object(fetcher.browser, "_navigate") as advance,
                    patch.object(fetcher.browser, "_new_detail_browser") as details,
                    patch.object(fetcher.browser._collector, "_detail_article", return_value=None),
                ):
                    items, error = fetcher.fetch_feed(feed, now=NOW)

                self.assertEqual(advance.call_args_list, [call(LISTING_URL + "&page=2"), call(LISTING_URL + "&page=3")])
                self.assertEqual([item.url for item in items], [recent["url"], late_listing_row["url"]])
                self.assertEqual(fetcher.browser.listing_stop_reason, "listing_exhausted")
                if problem == "undated":
                    details.assert_called_once()
                    self.assertIn("公开发布时间无法核实", error)
                else:
                    details.assert_not_called()
                    self.assertIsNone(error)

    def test_generic_listing_prefers_confirmed_end_over_inferred_order(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        recent = article("recent", "2026-12-05")
        first = semantic_listing(1, [recent, article("older", "2026-10-13")])
        last = semantic_listing(2, [article("old", "2026-10-12"), article("oldest", "2026-10-11")], last=True)
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=first),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=last),
            patch.object(fetcher.browser, "_navigate") as advance,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        advance.assert_called_once_with(LISTING_URL + "&page=2")
        self.assertEqual([item.url for item in items], [recent["url"]])
        self.assertEqual(fetcher.browser.listing_stop_reason, "listing_exhausted")
        self.assertTrue(fetcher.browser.listing_exhausted)
        self.assertIsNone(error)

    def test_generic_listing_keeps_only_the_candidate_group_confirmed_by_the_model(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        row = article("notice", "2026-12-01", "公告")
        other = article("related", "2026-12-01", "关联公告")
        page = {
            **listing(1, [], has_next=False), "article_scope": "ambiguous",
            "article_candidates": [
                {"id": 1, "articles": [row], "scoped": True, "publication_descending": False},
                {"id": 2, "articles": [other], "scoped": True, "publication_descending": False},
            ],
        }
        decider = Mock(return_value=1)
        fetcher.browser._collector.listing_decider = decider
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=page),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=page),
            patch("trendradar.crawler.agent_browser.website_collection.time.sleep"),
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        decider.assert_called_once_with(page)
        self.assertEqual([item.url for item in items], [row["url"]])
        self.assertEqual(error, "无法确认发布列表已读完")

    def test_generic_listing_asks_about_weak_candidates_after_retry_and_checks_short_date(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        feed.article_date_format = "%m月%d日 %H:%M"
        row = {**article("notice", "12月12日 23:50", "短日期公告"), "published_partial": True}
        other = article("related", "2026-12-12", "关联公告")
        first = {
            **listing(1, [], has_next=False), "article_scope": "unscoped",
            "article_candidates": [
                {"id": 1, "articles": [other], "scoped": True, "publication_descending": False},
            ],
        }
        final = {
            **first,
            "article_candidates": [
                *first["article_candidates"],
                {"id": 2, "articles": [row], "scoped": True, "publication_descending": False},
            ],
        }
        decider = Mock(return_value=2)
        fetcher.browser._collector.listing_decider = decider
        details = Mock()
        details._page.return_value = (
            row["url"],
            '<meta name="PubDate" content="2026-12-12 23:50:00">'
            '<article><h1>短日期公告</h1><p>这是公告正文。</p></article>',
        )
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=first),
            patch.object(fetcher.browser, "_listing_snapshot", side_effect=[first, final]) as snapshot,
            patch.object(fetcher.browser, "_new_detail_browser", return_value=details),
            patch("trendradar.crawler.agent_browser.website_collection.time.sleep"),
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        self.assertEqual(snapshot.call_count, 2)
        decider.assert_called_once_with(final)
        details._page.assert_called_once_with(row["url"])
        details._read_page.assert_not_called()
        self.assertEqual([(item.url, item.published_at) for item in items], [
            (row["url"], "2026-12-12T23:50:00+08:00"),
        ])
        self.assertEqual(error, "无法确认发布列表已读完")

    def test_generic_listing_backfills_short_dates_only_from_unambiguous_matching_details(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        titles = (("matched", "核实的公告"), ("mismatch", "时分不同的公告"), ("ambiguous", "日期有歧义的公告"))
        rows = [
            {**article(number, "12月12日 23:50", title), "published_partial": True}
            for number, title in titles
        ]
        page = semantic_listing(1, rows, last=True)
        dates_by_row = [
            ["2026年12月12日 23:50"],
            ["2026年12月12日 23:49"],
            ["2026年12月12日 23:50", "2025年12月12日 23:50"],
        ]
        details = Mock()
        details._page.side_effect = [
            (row["url"], f'<div><div>{row["title"]}</div><div>{dates[0]}</div></div>')
            for row, dates in zip(rows, dates_by_row)
        ]
        details._read_page.side_effect = [
            {"url": row["url"], "dates": dates} for row, dates in zip(rows, dates_by_row)
        ]
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=page),
            patch.object(fetcher.browser, "_new_detail_browser", return_value=details),
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        self.assertEqual(details._page.call_args_list, [call(row["url"]) for row in rows])
        self.assertEqual(details._read_page.call_args_list, [
            call("www.csrc.gov.cn", ANY, detect_challenge=True) for _ in rows
        ])
        self.assertEqual([(item.url, item.title, item.published_at) for item in items], [
            (rows[0]["url"], rows[0]["title"], "2026-12-12T23:50:00+08:00"),
        ])
        self.assertEqual(fetcher.browser.listing_stop_reason, "listing_exhausted")
        self.assertEqual(error, "2 条记录的公开发布时间无法核实")

    def test_generic_empty_listing_requires_positive_page_evidence(self):
        fetcher, feed = self.fetcher(automatic_listing=True)
        empty = {**listing(1, [], has_next=False), "article_scope": "unscoped", "article_candidates": []}
        decider = Mock()
        fetcher.browser._collector.listing_decider = decider
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=empty),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=empty),
            patch("trendradar.crawler.agent_browser.website_collection.time.sleep"),
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)
        self.assertEqual(items, [])
        self.assertIsNotNone(error)
        self.assertFalse(fetcher.browser.listing_exhausted)

        with patch.object(fetcher.browser, "_listing_page", return_value={**empty, "listing_empty_confirmed": True}):
            items, error = fetcher.fetch_feed(feed, now=NOW)
        self.assertEqual(items, [])
        self.assertIsNone(error)
        self.assertTrue(fetcher.browser.listing_exhausted)
        decider.assert_not_called()

    def test_disclosure_documents_use_listing_dates_without_opening_files(self):
        url = "https://www.stcn.com/ipo/xinpi.html"
        feed = RSSFeedConfig(
            "ipo", "资本市场", url, kind="website", lookback_days=30,
            listing_item_selector="#ipo-xinpi-table > tbody > tr",
            listing_date_selector="td:nth-child(4)", listing_newest_first=True,
            next_page_selector=".list-pagination .next",
            browser_resource_hosts=("static-web.stcn.com",),
            listing_document_hosts=("static.sse.com.cn", "www.bse.cn"),
        )
        fetcher = RSSFetcher([feed], timezone="Asia/Shanghai")
        self.addCleanup(fetcher.session.close)
        sse = "http://static.sse.com.cn/disclosure/notice.pdf"
        bse = "https://www.bse.cn/disclosure/boundary.pdf"
        pages = [
            {"url": url, "articles_scoped": True, "articles": [
                {"url": sse, "title": "交易所公告", "published": "2026-12-13"},
                {"url": "https://unlisted.example.org/notice.pdf", "title": "其他来源", "published": "2026-12-13"},
            ], "entries": [{"id": 1, "selected": True, "enabled": True, "selector": ".next", "href": ""}]},
            {"url": url, "articles_scoped": True, "articles": [
                {"url": bse, "title": "边界日公告", "published": "2026-11-13"},
                {"url": "https://www.bse.cn/disclosure/old.pdf", "title": "旧公告", "published": "2026-11-12"},
            ]},
        ]
        with (
            patch.object(fetcher.browser, "_listing_page", return_value=pages[0]),
            patch.object(fetcher.browser, "_listing_snapshot", return_value=pages[1]),
            patch.object(fetcher.browser, "_run") as run,
            patch.object(fetcher.browser, "_new_detail_browser") as details,
        ):
            items, error = fetcher.fetch_feed(feed, now=NOW)

        self.assertEqual(run.call_args_list, [call("scrollintoview", ".next"), call("click", ".next")])
        details.assert_not_called()
        self.assertIn("static-web.stcn.com", fetcher.browser.resource_hosts)
        self.assertNotIn("static.sse.com.cn", fetcher.browser.hosts.split(","))
        self.assertEqual([(item.url, item.published_at) for item in items], [
            (sse, "2026-12-13"), (bse, "2026-11-13"),
        ])
        self.assertEqual(fetcher.browser.listing_stop_reason, "window_covered")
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
            patch("trendradar.crawler.agent_browser.website_collection.time.sleep"),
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
