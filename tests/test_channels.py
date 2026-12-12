import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from trendradar.channels import CatalogError, ChannelConflict, change_channel, load_channels, public_channels


class ChannelEditsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = Path(directory.name) / "channels.json"
        self.catalog.write_text(json.dumps({"version": 1, "channels": [], "notes": "keep this"}))
        self.rss = {
            "id": "energy", "name": "Energy News", "category": "Energy", "kind": "rss",
            "homepage": "https://example.org/", "url": "https://example.org/feed.xml",
        }

    def test_add_disable_enable_and_delete_through_catalog(self):
        added = change_channel(self.catalog, "add", payload=self.rss)
        self.assertTrue(added["enabled"])
        self.assertNotIn("url", public_channels(self.catalog)["items"][0])
        self.assertEqual(load_channels(self.catalog)[0]["url"], self.rss["url"])
        change_channel(self.catalog, "toggle", "energy", {"enabled": False})
        self.assertFalse(load_channels(self.catalog)[0]["enabled"])
        change_channel(self.catalog, "toggle", "energy", {"enabled": True})
        self.assertTrue(load_channels(self.catalog)[0]["enabled"])
        change_channel(self.catalog, "delete", "energy")
        self.assertEqual(load_channels(self.catalog), [])
        self.assertEqual(json.loads(self.catalog.read_text())["notes"], "keep this")

    def test_invalid_edits_leave_existing_catalog_intact(self):
        change_channel(self.catalog, "add", payload=self.rss)
        before = self.catalog.read_bytes()
        for invalid in (
            {**self.rss, "id": "bad-max", "max_items": None},
            {**self.rss, "id": "rss-with-rule", "article_path": "/news/.+"},
            {**self.rss, "id": "bad-web", "kind": "website", "article_path": "/news/["},
            {**self.rss, "id": "insecure-web", "kind": "website", "url": "http://example.org/news"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                change_channel(self.catalog, "add", payload=invalid)
        with self.assertRaises(ChannelConflict):
            change_channel(self.catalog, "add", payload=self.rss)
        with self.assertRaises(KeyError):
            change_channel(self.catalog, "delete", "missing")
        self.assertEqual(self.catalog.read_bytes(), before)

    def test_rss_homepage_defaults_to_subscription_origin(self):
        feed = {**self.rss, "url": "https://feeds.example.org:8443/news.xml?edition=uk#latest"}
        del feed["homepage"]
        added = change_channel(self.catalog, "add", payload=feed)
        self.assertEqual(added["homepage"], "https://feeds.example.org:8443/")
        self.assertEqual(added["source_url"], feed["url"])
        self.assertEqual(load_channels(self.catalog)[0]["url"], feed["url"])
        explicit = change_channel(self.catalog, "add", payload={
            **feed, "id": "explicit-homepage", "homepage": "https://publisher.example.org/news/",
        })
        self.assertEqual(explicit["homepage"], "https://publisher.example.org/news/")

    def test_website_can_be_added_with_just_basic_fields_and_listing(self):
        site = {"name": "Energy News", "kind": "website", "url": "https://example.org/news/?channelid=123#latest"}
        added = change_channel(self.catalog, "add", payload=site)
        self.assertRegex(added["id"], r"^website-[a-f0-9]{16}$")
        self.assertEqual(added["homepage"], "https://example.org/")
        self.assertEqual(added["source_url"], site["url"])
        self.assertEqual(public_channels(self.catalog)["items"][0]["source_url"], site["url"])
        self.assertEqual(added["category"], "未分类")
        self.assertTrue(added["enabled"])
        self.assertNotIn("article_path", load_channels(self.catalog)[0])
        with self.assertRaises(ChannelConflict):
            change_channel(self.catalog, "add", payload=site)

    def test_minimal_rss_channels_on_same_site_have_distinct_ids(self):
        feed = {"name": "Energy News", "kind": "rss", "url": self.rss["url"]}
        first = change_channel(self.catalog, "add", payload=feed)
        second = change_channel(self.catalog, "add", payload={**feed, "url": self.rss["url"] + "?edition=uk"})
        self.assertNotEqual(first["id"], second["id"])
        change_channel(self.catalog, "delete", first["id"])
        self.assertEqual(change_channel(self.catalog, "add", payload=feed)["id"], first["id"])

    def test_new_channel_saves_the_default_visit_limit_and_can_edit_it(self):
        added = change_channel(self.catalog, "add", payload=self.rss)
        self.assertEqual(added["max_visits"], 100)
        before = self.catalog.read_bytes()
        with self.assertRaises(ValueError):
            change_channel(self.catalog, "max_visits", added["id"], {"max_visits": 0})
        self.assertEqual(self.catalog.read_bytes(), before)
        edited = change_channel(self.catalog, "max_visits", added["id"], {"max_visits": 8})
        self.assertEqual(edited["max_visits"], 8)
        self.assertEqual(load_channels(self.catalog)[0]["max_visits"], 8)

    def test_website_dashboard_rejects_legacy_channel_edits(self):
        rss = change_channel(self.catalog, "add", payload=self.rss)
        site = {"kind": "website", "name": "Site", "url": "https://example.org/news/"}
        website = change_channel(self.catalog, "add", payload=site, allowed_kinds={"website"})
        self.assertEqual(public_channels(self.catalog, kinds={"website"})["items"], [website])
        with self.assertRaises(ValueError):
            change_channel(self.catalog, "add", payload=self.rss, allowed_kinds={"website"})
        with self.assertRaises(KeyError):
            change_channel(self.catalog, "toggle", rss["id"], {"enabled": False}, allowed_kinds={"website"})
        self.assertTrue(load_channels(self.catalog)[0]["enabled"])

    def test_invalid_catalog_is_not_replaced(self):
        self.catalog.write_text('{"version": 1, "channels": [')
        with self.assertRaises(CatalogError):
            change_channel(self.catalog, "add", payload=self.rss)
        self.assertEqual(self.catalog.read_text(), '{"version": 1, "channels": [')

    def test_concurrent_edits_keep_all_distinct_channels(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(
                lambda i: change_channel(self.catalog, "add", payload={**self.rss, "id": f"energy-{i}"}),
                range(12),
            ))
        self.assertEqual({channel["id"] for channel in load_channels(self.catalog)}, {f"energy-{i}" for i in range(12)})
