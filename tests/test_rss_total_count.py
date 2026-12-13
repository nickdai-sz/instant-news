"""RSS totals follow the selected report data, including early-return paths."""

import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

# Keep standalone test runs offline during LiteLLM's import.
with patch.dict(os.environ, {"LITELLM_LOCAL_MODEL_COST_MAP": "True"}):
    from trendradar.__main__ import NewsAnalyzer
    from trendradar.ai.filter_pipeline import AIFilterPipeline
    from trendradar.notification.dispatcher import NotificationDispatcher
    from trendradar.notification.splitter import split_content_into_batches
    from trendradar.report.html import render_html_content
    from trendradar.storage.base import RSSData, RSSItem


def _rss_data(items):
    return RSSData(
        date="2026-10-29", crawl_time="12:00",
        items={"feed": list(items)}, id_to_name={"feed": "Feed"},
    )


def _make_analyzer(report_mode, new_items, current_items, daily_items):
    analyzer = NewsAnalyzer.__new__(NewsAnalyzer)
    analyzer.report_mode = report_mode
    analyzer.frequency_file = None
    analyzer.rank_threshold = 5
    analyzer._rss_total_count = 0

    ctx = MagicMock()
    ctx.config = {
        "DISPLAY": {"REGIONS": {"RSS": True}},
        "TIMEZONE": "Asia/Shanghai",
    }
    ctx.timezone = "Asia/Shanghai"
    ctx.rss_config = {"FRESHNESS_FILTER": {"ENABLED": False, "MAX_AGE_DAYS": 1}}
    ctx.rss_feeds = []
    # 模拟关键词未命中、后续仍可能由 AI 筛选出内容的情况。
    ctx.load_frequency_words.return_value = (
        [{"required": [], "normal": ["不会命中的关键词"], "group_key": "不会命中的关键词"}],
        [],
        [],
    )
    analyzer.ctx = ctx

    storage = MagicMock()
    storage.detect_new_rss_items.return_value = {"feed": list(new_items)}
    storage.get_latest_rss_data.return_value = _rss_data(current_items)
    storage.get_rss_data.return_value = _rss_data(daily_items)
    analyzer.storage_manager = storage

    return analyzer


class RssTotalCountTests(unittest.TestCase):
    MODE_TOTALS = (("incremental", 2), ("current", 4), ("daily", 6))

    def setUp(self):
        self.items = [
            RSSItem(
                title=f"RSS 条目 {i}", url=f"https://example.com/{i}",
                feed_id="feed", published_at="2026-10-29T08:00:00+08:00",
            )
            for i in range(6)
        ]
        self.rss_data = _rss_data(self.items[:4])

    def make_analyzer(self, mode):
        return _make_analyzer(mode, self.items[:2], self.items[:4], self.items)

    def test_total_count_kept_when_keyword_match_is_empty(self):
        for mode, expected in self.MODE_TOTALS:
            with self.subTest(mode=mode):
                analyzer = self.make_analyzer(mode)
                rss_stats, _, raw_items, _ = analyzer._process_rss_data_by_mode(self.rss_data)

                self.assertIsNone(rss_stats)
                self.assertEqual(len(raw_items), expected)
                self.assertEqual(analyzer._rss_total_count, expected)

    def test_total_count_preserved_when_keywords_match_or_are_unconfigured(self):
        keyword_groups = [{"required": [], "normal": ["RSS"], "group_key": "RSS"}]
        for mode, expected in self.MODE_TOTALS:
            for groups in (keyword_groups, []):
                with self.subTest(mode=mode, groups=groups):
                    analyzer = self.make_analyzer(mode)
                    analyzer.ctx.load_frequency_words.return_value = (groups, [], [])
                    rss_stats, _, _, _ = analyzer._process_rss_data_by_mode(self.rss_data)

                    self.assertEqual(sum(stat["count"] for stat in rss_stats), expected)
                    self.assertEqual(analyzer._rss_total_count, expected)

    def test_total_count_kept_when_rss_display_is_disabled(self):
        for mode, expected in self.MODE_TOTALS:
            with self.subTest(mode=mode):
                analyzer = self.make_analyzer(mode)
                analyzer.ctx.config["DISPLAY"]["REGIONS"]["RSS"] = False
                rss_stats, new_stats, raw_items, _ = analyzer._process_rss_data_by_mode(self.rss_data)

                self.assertIsNone(rss_stats)
                self.assertIsNone(new_stats)
                self.assertEqual(len(raw_items), expected)
                self.assertEqual(analyzer._rss_total_count, expected)

    def test_total_count_is_cleared_when_there_are_no_items(self):
        for mode, _ in self.MODE_TOTALS:
            with self.subTest(mode=mode):
                analyzer = self.make_analyzer(mode)
                analyzer._process_rss_data_by_mode(self.rss_data)
                self.assertGreater(analyzer._rss_total_count, 0)
                analyzer.storage_manager.detect_new_rss_items.return_value = {}
                analyzer.storage_manager.get_latest_rss_data.return_value = None
                analyzer.storage_manager.get_rss_data.return_value = None

                rss_stats, _, _, _ = analyzer._process_rss_data_by_mode(self.rss_data)

                self.assertIsNone(rss_stats)
                self.assertEqual(analyzer._rss_total_count, 0)

    def test_total_count_uses_the_results_from_the_channel_window(self):
        self.items[0].published_at = "2026-10-20T08:00:00+08:00"
        now = datetime(2026, 10, 29, 4, tzinfo=timezone.utc)
        with patch("trendradar.utils.time.get_configured_time", return_value=now):
            for mode, expected in self.MODE_TOTALS:
                with self.subTest(mode=mode):
                    analyzer = self.make_analyzer(mode)
                    analyzer.ctx.rss_config["FRESHNESS_FILTER"]["ENABLED"] = True
                    _, _, raw_items, _ = analyzer._process_rss_data_by_mode(self.rss_data)

                    self.assertEqual(len(raw_items), expected)
                    self.assertEqual(analyzer._rss_total_count, expected)

    def test_website_items_bypass_keywords_and_report_caps_in_all_modes(self):
        website_items = [
            RSSItem(
                title="发行人公告" if index in (0, 1) else f"发行人公告 {index}",
                url=f"https://example.com/disclosures/{index}.pdf",
                feed_id="website",
                published_at=f"2026-10-{index + 1:02d}",
            ) for index in range(24)
        ]
        newest = website_items[-2:]
        for mode, expected in (("incremental", newest), ("current", website_items), ("daily", website_items)):
            with self.subTest(mode=mode):
                analyzer = self.make_analyzer(mode)
                analyzer.ctx.rss_feeds = [
                    {"id": "feed", "kind": "rss"},
                    {"id": "website", "kind": "website"},
                ]
                analyzer.ctx.config["MAX_NEWS_PER_KEYWORD"] = 1
                analyzer.storage_manager.detect_new_rss_items.return_value["website"] = newest
                for read in (analyzer.storage_manager.get_latest_rss_data, analyzer.storage_manager.get_rss_data):
                    read.return_value.items["website"] = website_items
                    read.return_value.id_to_name["website"] = "披露来源"
                self.rss_data.id_to_name["website"] = "披露来源"

                rss_stats, _, raw_items, rss_new_urls = analyzer._process_rss_data_by_mode(self.rss_data)

                self.assertIsNone(rss_stats)
                self.assertTrue(all(item["feed_id"] == "feed" for item in raw_items))
                self.assertTrue(rss_new_urls.isdisjoint(item.url for item in website_items))
                groups = analyzer._website_report_items
                self.assertEqual([group["word"] for group in groups], ["披露来源"])
                self.assertEqual([item["url"] for item in groups[0]["titles"]], [item.url for item in reversed(expected)])
                self.assertEqual({item["url"] for item in groups[0]["titles"] if item["is_new"]}, {item.url for item in newest})

                report_data = {"stats": [], "new_titles": [], "failed_ids": [], "website_items": groups}
                html = render_html_content(report_data, 0, mode=mode, region_order=["rss"])
                batches = split_content_into_batches(report_data, "dingtalk", mode=mode, region_order=["rss"])
                for rendered in (html, "\n".join(batches)):
                    self.assertIn("网页采集", rendered)
                    self.assertTrue(all(item.url in rendered for item in expected))

    def test_ai_classifier_excludes_website_items_and_historical_matches(self):
        storage = MagicMock()
        rss = {"id": 1, "source_id": "feed", "source_type": "rss", "tag": "主题", "title": "普通 RSS"}
        website = {**rss, "id": 2, "source_id": "website", "title": "发行人公告"}
        storage.get_all_news_ids.return_value = []
        storage.get_all_rss_ids.return_value = [rss, website]
        storage.get_analyzed_news_ids.return_value = set()
        pipeline = AIFilterPipeline(
            {"RSS": {"ENABLED": True, "FEEDS": [{"id": "website", "kind": "website"}]}},
            storage,
            lambda: datetime(2026, 10, 29, 4, tzinfo=timezone.utc),
        )

        self.assertEqual(pipeline._collect_pending_news("interests.txt")[1], [rss])
        result = pipeline._build_filter_result([website, rss], [{"tag": "主题"}], 1)
        self.assertEqual([item["title"] for item in result.tags[0]["items"]], ["普通 RSS"])

    def test_website_only_report_and_notification_do_not_load_keywords_or_run_ai(self):
        item = RSSItem(
            title="发行人公告", url="https://example.com/disclosure.pdf",
            feed_id="website", published_at="2026-10-29",
        )
        rss_data = RSSData(
            date="2026-10-29", crawl_time="12:00",
            items={"website": [item]}, id_to_name={"website": "披露来源"},
        )
        analyzer = _make_analyzer("incremental", [], [], [])
        ctx = analyzer.ctx
        ctx.rss_feeds = [{"id": "website", "kind": "website"}]
        ctx.config.update({
            "ENABLE_CRAWLER": False,
            "ENABLE_NOTIFICATION": True,
            "SHOW_VERSION_UPDATE": False,
            "STORAGE": {"FORMATS": {"HTML": True}},
            "AI_ANALYSIS": {"ENABLED": True},
        })
        ctx.config["DISPLAY"]["REGIONS"]["HOTLIST"] = False
        ctx.generate_html.return_value = "report.html"
        ctx.prepare_report.return_value = {"stats": [], "new_titles": [], "failed_ids": []}
        ctx.create_notification_dispatcher.return_value.dispatch_all.return_value = {"dingtalk": True}
        analyzer.storage_manager.detect_new_rss_items.return_value = rss_data.items
        analyzer._has_notification_configured = MagicMock(return_value=True)
        analyzer._should_open_browser = MagicMock(return_value=False)
        analyzer._run_ai_analysis = MagicMock()
        analyzer.proxy_url = None
        analyzer.is_docker_container = False
        analyzer._rss_report_source_total = analyzer._rss_report_source_failed = 0
        analyzer._search_total_count = analyzer._search_topic_total = analyzer._search_topic_failed = 0
        schedule = SimpleNamespace(
            report_mode="incremental", frequency_file=None, filter_method="ai", interests_file=None,
            search_file=None, collect=True, search=False, push=True, once_push=False,
        )

        rss_stats, new_stats, raw_items, new_urls = analyzer._process_rss_data_by_mode(rss_data)
        self.assertIsNone(rss_stats)
        self.assertIsNone(raw_items)
        ctx.config["DISPLAY"]["REGIONS"]["RSS"] = False
        analyzer._execute_mode_strategy(
            analyzer._get_mode_strategy(), {}, {}, [], rss_items=rss_stats, rss_new_items=new_stats,
            raw_rss_items=raw_items, rss_new_urls=new_urls, schedule=schedule,
        )

        ctx.load_frequency_words.assert_not_called()
        ctx.run_ai_filter.assert_not_called()
        analyzer._run_ai_analysis.assert_not_called()
        generated = ctx.generate_html.call_args.kwargs["report_metadata"]["website_items"]
        dispatched = ctx.create_notification_dispatcher.return_value.dispatch_all.call_args.kwargs["report_data"]
        dispatcher = NotificationDispatcher(ctx.config, ctx.get_time, split_content_into_batches)
        filtered = dispatcher._apply_display_regions(
            dispatched, ctx.config["DISPLAY"]["REGIONS"],
        )[0]
        self.assertEqual(filtered["website_items"], generated)
        self.assertEqual(generated[0]["titles"][0]["url"], item.url)


if __name__ == "__main__":
    unittest.main()
