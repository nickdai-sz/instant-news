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
    from trendradar.core.collection_schedule import CollectionRun
    from trendradar.crawler.search.query_parser import parse_search_queries_content
    from trendradar.storage.base import RSSData, SearchData


class CollectionScheduleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data_dir = directory.name
        self.now = datetime(2026, 12, 12, 22, tzinfo=ZoneInfo("Asia/Shanghai"))

    def test_website_frequency_and_retry_from_the_collector(self):
        feeds = [
            {"id": "daily", "name": "Daily", "kind": "website", "url": "https://example.org/daily"},
            {"id": "hourly", "name": "Hourly", "kind": "website", "url": "https://example.org/hourly", "frequency": "1h"},
            {"id": "rss", "name": "RSS", "kind": "rss", "url": "https://example.org/rss"},
        ]
        analyzer = self.make_analyzer({"RSS": {"ENABLED": True, "FEEDS": feeds}})
        attempts = []

        def fetch(**kwargs):
            ordered = [feed.id for feed in kwargs["feeds"]]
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
            ["daily", "hourly", "rss"], ["hourly", "rss"], ["rss"], ["hourly", "rss"], ["daily", "rss"],
        ])

    def test_search_frequency_and_save_failure_from_the_collector(self):
        queries = Path(self.data_dir) / "search.txt"
        queries.write_text("[Daily]\nconsent\n\n[Hourly]\nrenewables\n@frequency:1h\n", encoding="utf-8")
        analyzer = self.make_analyzer({"WEB_SEARCH": {"ENABLED": True, "QUERIES_FILE": str(queries)}})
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

    def test_invalid_search_frequency_is_not_sent_as_a_query(self):
        with self.assertRaisesRegex(ValueError, "@frequency"):
            parse_search_queries_content("renewables\n@frequency:0h")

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
