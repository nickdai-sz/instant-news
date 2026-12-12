import tempfile
import unittest
from pathlib import Path

from trendradar.channels import change_channel, load_channels
from trendradar.crawler.search.query_parser import load_search_queries
from webhook_receiver.collection import change_settings, read_settings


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

    def test_website_frequency_can_be_set_and_cleared_without_touching_rules(self):
        catalog = self.path / "channels.json"
        catalog.write_text('{"version": 1, "channels": []}')
        site = {"kind": "website", "name": "Site", "url": "https://example.org/news", "article_path": "/news/.+"}
        item = change_channel(catalog, "add", payload={**site, "frequency": "6h"})
        self.assertEqual(item["frequency"], "6h")
        item = change_channel(catalog, "frequency", item["id"], {"frequency": None})
        self.assertIsNone(item["frequency"])
        stored = load_channels(catalog)[0]
        self.assertEqual(stored["article_path"], site["article_path"])
        self.assertNotIn("frequency", stored)
