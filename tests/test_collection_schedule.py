import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

with patch.dict(os.environ, {"LITELLM_LOCAL_MODEL_COST_MAP": "True"}):
    from trendradar.__main__ import NewsAnalyzer
    from trendradar.context import AppContext
    from trendradar.core.collection_schedule import CollectionRun, collector_slot
    from trendradar.core.loader import load_collection_frequencies
    from trendradar.crawler.search.query_parser import parse_search_queries_content
    from trendradar.storage.articles import article_db_path
    from trendradar.storage.base import RSSData, RSSItem, SearchData, SearchItem
    from webhook_receiver.__main__ import Inbox


class CollectionScheduleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data_dir = directory.name
        self.now = datetime(2026, 12, 12, 22, tzinfo=ZoneInfo("Asia/Shanghai"))

    def test_website_and_rss_follow_their_own_frequencies(self):
        feeds = [
            {"id": "daily", "name": "Daily", "kind": "website", "url": "https://example.org/daily"},
            {"id": "hourly", "name": "Hourly", "kind": "website", "url": "https://example.org/hourly", "frequency": "1h"},
            {"id": "rss", "name": "RSS", "kind": "rss", "url": "https://example.org/rss", "frequency": "2h", "lookback_days": 3},
        ]
        analyzer = self.make_analyzer({"RSS": {"ENABLED": True, "FEEDS": feeds}})
        attempts = []

        def fetch(**kwargs):
            ordered = [feed.id for feed in kwargs["feeds"]]
            self.assertEqual([feed.lookback_days for feed in kwargs["feeds"]], [3 if feed_id == "rss" else 1 for feed_id in ordered])
            attempts.append(ordered)
            failed = ["hourly"] if len(attempts) == 1 else []
            return Mock(fetch_all=Mock(return_value=RSSData(
                self.now.date().isoformat(), self.now.strftime("%H:%M"),
                {feed_id: [] for feed_id in ordered if feed_id not in failed}, failed_ids=failed,
            )))

        with patch("trendradar.crawler.rss.RSSFetcher", side_effect=fetch):
            analyzer._crawl_rss_data()
            self.now += timedelta(minutes=15)
            analyzer._crawl_rss_data()
            analyzer._crawl_rss_data()
            self.now += timedelta(hours=1)
            analyzer._crawl_rss_data()
            self.now += timedelta(minutes=45)
            analyzer._crawl_rss_data()
        self.assertEqual(attempts, [
            ["daily", "hourly", "rss"], ["hourly"], ["hourly"], ["daily", "rss"],
        ])

    def test_search_frequency_and_save_failure_from_the_collector(self):
        queries = Path(self.data_dir) / "search.txt"
        queries.write_text("[Daily]\nconsent\n\n[Hourly]\nrenewables\n@frequency:1h\n", encoding="utf-8")
        analyzer = self.make_analyzer({
            "COLLECTION_FREQUENCIES": load_collection_frequencies({"collection": {
                "default_frequency": "1h", "default_frequencies": {"search": "daily"},
            }}),
            "WEB_SEARCH": {"ENABLED": True, "QUERIES_FILE": str(queries)},
        })
        analyzer.storage_manager.save_search_data.side_effect = [False, True, True]
        attempts = []

        def fetch(**kwargs):
            topics = kwargs["topics"]
            attempts.append([(topic.name, topic.queries) for topic in topics])
            return Mock(fetch_all=Mock(return_value=SearchData(
                self.now.date().isoformat(), self.now.strftime("%H:%M"), {topic.id: [] for topic in topics},
            )))

        with patch("trendradar.crawler.search.WebSearchFetcher", side_effect=fetch):
            analyzer._crawl_web_search_data()
            analyzer._crawl_web_search_data()
            analyzer._crawl_web_search_data()
            self.now += timedelta(hours=1)
            analyzer._crawl_web_search_data()
        hourly = ("Hourly", ["renewables"])
        both = [("Daily", ["consent"]), hourly]
        self.assertEqual(attempts, [both, both, [hourly]])

    def test_scheduled_rss_collects_by_type_and_respects_channel_overrides(self):
        feeds = [
            {"id": "website", "name": "Website", "kind": "website", "url": "https://example.org/news"},
            {"id": "rss", "name": "Hourly RSS", "kind": "rss", "url": "https://example.org/rss"},
            {"id": "daily-rss", "name": "Daily RSS", "kind": "rss", "frequency": "daily", "url": "https://example.org/feed"},
        ]
        analyzer = self.make_analyzer({
            "COLLECTION_FREQUENCIES": load_collection_frequencies({"collection": {"default_frequency": "daily"}}),
            "RSS": {"ENABLED": True, "FEEDS": feeds},
            "GENERIC_WEBHOOK_URL": "http://127.0.0.1:8765/webhook",
        })
        analyzer.ctx.create_scheduler = Mock(return_value=Mock(resolve=Mock(return_value=Mock(collect=True))))
        attempts = []

        def fetch(**kwargs):
            ordered = [feed.id for feed in kwargs["feeds"]]
            attempts.append(ordered)
            return Mock(fetch_all=Mock(return_value=RSSData(
                self.now.date().isoformat(), self.now.strftime("%H:%M"),
                {feed_id: [RSSItem(feed_id, feed_id, url=f"https://example.org/{feed_id}")] for feed_id in ordered},
            )))

        with (
            patch("trendradar.crawler.rss.RSSFetcher", side_effect=fetch),
            patch("trendradar.__main__.send_article_webhooks", return_value=True) as push,
        ):
            self.assertEqual(analyzer.run_scheduled_rss(), 0)
            self.now += timedelta(minutes=45)
            self.assertEqual(analyzer.run_scheduled_rss(), 0)
            self.now += timedelta(minutes=15)
            self.assertEqual(analyzer.run_scheduled_rss(), 0)
        self.assertEqual(attempts, [["rss", "daily-rss"], ["rss"]])
        self.assertEqual(
            [[item["method"] for item in call.args[1]] for call in push.call_args_list],
            [["rss", "rss"], ["rss"]],
        )

    def test_overlapping_runs_and_search_file_scope(self):
        frequencies = {"daily": "daily", "free": "always"}
        first = CollectionRun(self.data_dir, "search", self.now, frequencies, scope="first.txt")
        self.addCleanup(first.close)
        concurrent = CollectionRun(self.data_dir, "search", self.now, frequencies, scope="first.txt")
        self.addCleanup(concurrent.close)
        self.assertEqual(concurrent.due, {"free"})

        first.record_success({"daily"}, "2026-12-12", "22:00")
        followup = CollectionRun(self.data_dir, "search", self.now, frequencies, scope="first.txt")
        self.assertEqual(followup.cached_times, {"daily": "22:00"})
        followup.close()
        another_file = CollectionRun(self.data_dir, "search", self.now, frequencies, scope="second.txt")
        self.addCleanup(another_file.close)
        self.assertEqual(another_file.due, {"daily", "free"})

    def test_manual_collection_records_website_and_search_even_when_push_fails(self):
        queries = Path(self.data_dir) / "search.txt"
        queries.write_text("[Policy]\nconsent\n", encoding="utf-8")
        topic = parse_search_queries_content(queries.read_text())[0][0]
        analyzer = self.make_analyzer({
            "RSS": {"ENABLED": True, "FEEDS": [
                {"id": "site", "name": "Website", "kind": "website", "url": "https://example.org/news"},
            ]},
            "WEB_SEARCH": {"ENABLED": True, "QUERIES_FILE": str(queries)},
        })
        date = self.now.date().isoformat()
        url = "https://example.org/news/article"
        rss = RSSData(date, "22:00", {"site": [RSSItem("Title", "site", url=url)]}, {"site": "Website"})
        results = SearchData(date, "22:00", {topic.id: [SearchItem("Title", topic.id, url=url)]})
        with (
            patch("trendradar.crawler.rss.RSSFetcher", return_value=Mock(fetch_all=Mock(return_value=rss))),
            patch("trendradar.crawler.search.WebSearchFetcher", return_value=Mock(fetch_all=Mock(return_value=results))),
            patch("trendradar.__main__.send_article_webhooks", return_value=False),
        ):
            self.assertEqual(analyzer.run_manual(), 1)

        library = Inbox(article_db_path(self.data_dir)).search_articles("", 1)
        self.assertEqual(library["total"], 1)
        self.assertEqual({source["method"] for source in library["items"][0]["sources"]}, {"website", "search"})
        self.assertFalse(library["items"][0]["delivered"])

    def test_manual_and_scheduled_collection_share_a_run_slot(self):
        with collector_slot(self.data_dir) as scheduled:
            self.assertTrue(scheduled)
            with collector_slot(self.data_dir) as manual:
                self.assertFalse(manual)
        with collector_slot(self.data_dir) as manual:
            self.assertTrue(manual)

    def test_invalid_search_frequency_is_not_sent_as_a_query(self):
        with self.assertRaisesRegex(ValueError, "@frequency"):
            parse_search_queries_content("renewables\n@frequency:0h")

    def test_manual_target_isolated_and_bypasses_daily_frequency(self):
        feeds = [
            {"id": "daily", "name": "Daily", "kind": "website", "url": "https://example.org/daily", "enabled": False},
            {"id": "other", "name": "Other", "kind": "website", "url": "https://example.org/other"},
        ]
        analyzer = self.make_analyzer({"RSS": {"ENABLED": True, "FEEDS": feeds}})
        scheduled = CollectionRun(self.data_dir, "website", self.now, {"daily": "daily"})
        scheduled.record_success({"daily"}, self.now.date().isoformat(), "10:00")
        scheduled.close()
        batch = RSSData(self.now.date().isoformat(), "22:00", {"daily": []})
        analyzer._collection_failed = False
        with patch("trendradar.crawler.rss.RSSFetcher", return_value=Mock(fetch_all=Mock(return_value=batch))) as fetcher:
            analyzer._crawl_rss_data(manual=True, target_id="daily")
        self.assertEqual([feed.id for feed in fetcher.call_args.kwargs["feeds"]], ["daily"])
        self.assertFalse(analyzer._collection_failed)

    def make_analyzer(self, config):
        analyzer = NewsAnalyzer.__new__(NewsAnalyzer)
        analyzer.ctx = AppContext({"COLLECTION_FREQUENCY": "daily", **config})
        analyzer.ctx.get_time = lambda: self.now
        analyzer.ctx.format_date = lambda: self.now.date().isoformat()
        analyzer.storage_manager = Mock(data_dir=self.data_dir)
        analyzer.storage_manager.detect_new_rss_items.return_value = {}
        analyzer.storage_manager.detect_new_search_items.return_value = {}
        analyzer.report_mode = "incremental"
        analyzer.proxy_url = None
        analyzer.search_file = None
        analyzer.frequency_file = None
        return analyzer
