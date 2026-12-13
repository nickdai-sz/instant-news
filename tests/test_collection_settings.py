import tempfile
import unittest
from pathlib import Path

from trendradar.channels import change_channel, load_channels
from trendradar.crawler.search.query_parser import load_search_queries
from webhook_receiver.collection import add_search_topic, change_settings, delete_search_topic, read_settings


class CollectionSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.config = self.path / "config.yaml"
        self.queries = self.path / "queries.txt"
        self.config.write_text(
            '# 主配置\ncollection:\n  default_frequency: "daily"  # 保留注释\n'
            f'web_search:\n  enabled: false\n  queries_file: "{self.queries}"\n'
        )

    def test_setting_changes_only_frequency_scalar(self):
        before = self.config.read_text()
        change_settings(self.config, {"frequency": "6h"})
        self.assertEqual(self.config.read_text(), before.replace('"daily"', '"6h"'))
        self.assertEqual(read_settings(self.config)["default_frequency"], "6h")

    def test_default_frequencies_for_each_kind(self):
        self.assertEqual(read_settings(self.config)["default_frequencies"], {
            "rss": "1h", "website": "daily", "search": "daily",
        })
        change_settings(self.config, {"kind": "search", "frequency": "6h"})
        change_settings(self.config, {"kind": "rss", "frequency": "30m"})
        saved = read_settings(self.config)
        self.assertEqual(saved["default_frequency"], "daily")
        self.assertEqual(saved["default_frequencies"], {"rss": "30m", "website": "daily", "search": "6h"})
        self.assertEqual(saved["default_lookback_days"], 1)
        self.assertIn('default_frequency: "daily"  # 保留注释', self.config.read_text())

    def test_kind_frequency_update_preserves_comments_and_other_settings(self):
        original = (
            "\ufeff# 主配置\r\ncollection:\r\n  default_frequencies:\r\n"
            '    rss: "1h"  # RSS 默认\r\n    website: "daily"  # 网站默认\r\n'
            "  default_lookback_days: 3\r\nweb_search: {}\r\n"
        )
        self.config.write_bytes(original.encode())
        change_settings(self.config, {"kind": "rss", "frequency": "2h"})
        updated = original.replace('"1h"', '"2h"').encode()
        self.assertEqual(self.config.read_bytes(), updated)
        for invalid in ({"kind": "hotlist", "frequency": "daily"}, {"kind": "rss", "frequency": "hourly"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                change_settings(self.config, invalid)
            self.assertEqual(self.config.read_bytes(), updated)

    def test_default_frequency_and_lookback_save_together(self):
        self.queries.write_text("[Policy]\nquery\n", encoding="utf-8")
        before = self.config.read_bytes()
        with self.assertRaises(ValueError):
            change_settings(self.config, {"frequency": "6h", "lookback_days": 0})
        self.assertEqual(self.config.read_bytes(), before)

        change_settings(self.config, {"frequency": "6h", "lookback_days": 3})
        saved = read_settings(self.config)
        self.assertEqual((saved["default_frequency"], saved["default_lookback_days"]), ("6h", 3))
        self.assertEqual(saved["search_topics"][0]["lookback_days"], 3)
        self.assertTrue(saved["search_topics"][0]["inherits_lookback"])
        self.assertIn(b'"6h"  # ', self.config.read_bytes())

        topic_id = saved["search_topics"][0]["id"]
        change_settings(self.config, {"topic_id": topic_id, "frequency": "30m", "lookback_days": 5})
        target = read_settings(self.config)["search_topics"][0]
        self.assertEqual((target["frequency"], target["lookback_days"], target["inherits_lookback"]), ("30m", 5, False))
        change_settings(self.config, {"topic_id": topic_id, "frequency": "30m", "lookback_days": None})
        target = read_settings(self.config)["search_topics"][0]
        self.assertEqual((target["frequency"], target["lookback_days"], target["inherits_lookback"]), ("30m", 3, True))

    def test_add_search_topic_after_global_filter_preserves_rules_and_line_endings(self):
        original = "\ufeff[GLOBAL_FILTER]\r\n!广告\r\n"
        self.queries.write_bytes(original.encode())
        topic = add_search_topic(self.config, {
            "kind": "search", "name": "储能政策", "queries": ["新型储能政策", "储能 site:gov.cn"], "frequency": "6h",
        })
        self.assertTrue(self.queries.read_bytes().decode().startswith(original))
        topics, words, _ = load_search_queries(str(self.queries))
        self.assertEqual(words, ["广告"])
        self.assertEqual(topics[0].queries, ["新型储能政策", "储能 site:gov.cn"])
        self.assertEqual(topics[0].id, topic["id"])
        self.assertEqual(topic["frequency"], "6h")
        self.assertEqual(topic["lookback_days"], 1)
        change_settings(self.config, {"topic_id": topic["id"], "lookback_days": 3})
        saved = read_settings(self.config)["search_topics"][0]
        self.assertEqual((saved["frequency"], saved["lookback_days"]), ("6h", 3))
        self.assertIn(b"@lookback_days:3\r\n", self.queries.read_bytes())

    def test_add_search_topic_rejects_standalone_directives(self):
        original = "[Policy]\n电网政策\n"
        self.queries.write_text(original)
        with self.assertRaises(ValueError):
            add_search_topic(self.config, {"kind": "search", "name": "Another", "queries": ["@frequency:1h"]})
        self.assertEqual(self.queries.read_text(), original)

    def test_delete_search_topic_preserves_section_and_duplicate_id(self):
        prefix = "\ufeff[GLOBAL_FILTER]\r\n!广告\r\n-site:example.org\r\n\r\n[SEARCH_TOPICS]\r\n# 搜索任务\r\n"
        remaining = "[Policy]\r\nsecond query\r\n@frequency:6h\r\n"
        self.queries.write_bytes((prefix + "[Policy]\r\nfirst query\r\n@max_visits:4\r\n\r\n" + remaining).encode())
        original = read_settings(self.config)["search_topics"]
        original_config = self.config.read_bytes()

        delete_search_topic(self.config, original[0]["id"])

        updated = self.queries.read_bytes()
        self.assertTrue(updated.startswith(prefix.encode()))
        self.assertTrue(updated.endswith(remaining.encode()))
        self.assertNotIn(b"first query", updated)
        self.assertNotIn(b"@max_visits:4", updated)
        self.assertEqual(read_settings(self.config)["search_topics"], original[1:])
        topics, words, sites = load_search_queries(str(self.queries))
        self.assertEqual([topic.queries for topic in topics], [["second query"]])
        self.assertEqual((words, sites), (["广告"], ["example.org"]))
        self.assertEqual(self.config.read_bytes(), original_config)

        with self.assertRaises(KeyError):
            delete_search_topic(self.config, original[0]["id"])
        self.assertEqual(self.queries.read_bytes(), updated)
        delete_search_topic(self.config, original[1]["id"])
        self.assertEqual(read_settings(self.config)["search_topics"], [])

    def test_adds_frequency_to_legacy_config(self):
        for text in ("﻿# 旧配置\r\nweb_search: {}\r\n", "collection:\nweb_search: {}\n", "{web_search: {}}\n"):
            with self.subTest(text=text):
                self.config.write_bytes(text.encode())
                change_settings(self.config, {"frequency": "daily"})
                self.assertEqual(read_settings(self.config)["default_frequency"], "daily")

    def test_search_override_preserves_bom_line_breaks_and_other_tasks(self):
        before = (
            "\ufeff[GLOBAL_FILTER]\r\n!advertising\r\n\r\n[SEARCH_TOPICS]\r\n"
            "[Policy]\r\nfirst query\r\n!exclude\r\n\r\n"
            "[Policy]\r\nsecond query\r\n@provider:deepseek\r\n"
        )
        self.queries.write_bytes(before.encode())
        topics = read_settings(self.config)["search_topics"]
        self.assertEqual(len(topics), 2)
        self.assertFalse(read_settings(self.config)["search_enabled"])

        change_settings(self.config, {"topic_id": topics[1]["id"], "frequency": "2d"})
        updated = before + "@frequency:2d\r\n"
        self.assertEqual(self.queries.read_bytes(), updated.encode())
        parsed, words, _ = load_search_queries(str(self.queries))
        self.assertEqual(words, ["advertising"])
        self.assertEqual([topic.frequency for topic in parsed], [None, "2d"])
        self.assertEqual(parsed[1].queries, ["second query"])
        change_settings(self.config, {"topic_id": topics[1]["id"], "frequency": None})
        self.assertEqual(self.queries.read_bytes(), before.encode())

    def test_new_search_topic_keeps_the_creation_limit_and_can_be_changed(self):
        self.queries.write_text("")
        topic = add_search_topic(self.config, {"kind": "search", "name": "Policy", "queries": ["query"]})
        self.assertEqual(topic["max_visits"], 100)
        change_settings(self.config, {"max_visits": 40})
        self.assertEqual(read_settings(self.config)["search_topics"][0]["max_visits"], 100)
        change_settings(self.config, {"topic_id": topic["id"], "max_visits": 4})
        self.assertIn("@max_visits:4", self.queries.read_text())
        self.assertEqual(read_settings(self.config)["search_topics"][0]["max_visits"], 4)

    def test_website_frequency_can_be_set_and_cleared_with_generic_collection(self):
        catalog = self.path / "channels.json"
        catalog.write_text('{"version": 1, "channels": []}')
        site = {"kind": "website", "name": "Site", "url": "https://example.org/news"}
        with self.assertRaisesRegex(ValueError, "通用采集"):
            change_channel(catalog, "add", payload={**site, "article_path": "/news/.+"})
        item = change_channel(catalog, "add", payload={**site, "frequency": "6h"})
        self.assertEqual(item["frequency"], "6h")
        item = change_channel(catalog, "frequency", item["id"], {"frequency": None})
        self.assertIsNone(item["frequency"])
        stored = load_channels(catalog)[0]
        self.assertEqual(stored["url"], site["url"])
        self.assertNotIn("frequency", stored)
