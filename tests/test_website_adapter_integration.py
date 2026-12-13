import json
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from trendradar.core.visit_budget import count_visit
from trendradar.crawler.agent_browser import AgentBrowser, adapters
from trendradar.crawler.agent_browser.adapter_loader import adapter_module_name
from trendradar.crawler.rss.fetcher import RSSFeedConfig, RSSFetcher


NOW = datetime(2026, 12, 13, 1, 4, tzinfo=ZoneInfo("Asia/Shanghai"))
HOST = "https://example.org"
ENTRY = HOST + "/releases?view=filings#/archive"
SECOND_PAGE = HOST + "/releases?view=filings&page=2#/archive"
THIRD_PAGE = HOST + "/releases?view=filings&page=3#/archive"
GENERIC_ENTRY = HOST + "/releases?view=registrations#/archive"
SPA_DETAIL = HOST + "/releases?view=filings#/filing/1983"

ADAPTER_SOURCE = """
from trendradar.crawler.agent_browser.adapter_contract import ListingPage, ListingRecord


class Adapter:
    def __init__(self):
        self.opened = False

    def open(self, session, window):
        if self.opened:
            raise RuntimeError("adapter instance reused across tasks")
        self.opened = True
        session.open()

    def read(self, session):
        result = session.read("({url: location.href, adapterFixture: true})")
        return ListingPage(
            result["url"],
            tuple(ListingRecord(**record) for record in result["records"]),
            next_page=result.get("next_page"),
            end_confirmed=result.get("end_confirmed", False),
        )

    def advance(self, session, next_page):
        session.open(next_page)


def create_adapter():
    return Adapter()
"""


def record(slug, published):
    return {"url": f"{HOST}/filings/{slug}", "title": slug, "published": published}


def channel(channel_id, url):
    return RSSFeedConfig.from_channel({
        "id": channel_id, "name": channel_id, "url": url, "kind": "website", "max_visits": 3,
    }, default_lookback_days=60)


@contextmanager
def install_adapter(source):
    name = adapter_module_name(ENTRY)
    with tempfile.TemporaryDirectory() as directory, patch.object(adapters, "__path__", [directory]):
        Path(directory, f"{name}.py").write_text(source, encoding="utf-8")
        try:
            yield
        finally:
            sys.modules.pop(f"{adapters.__name__}.{name}", None)
            vars(adapters).pop(name, None)


class BrowserFixture:
    """Simulate the browser transport while using the real collector and sessions."""

    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.urls = {}

    def __call__(self, browser, command, *arguments):
        if command == "open":
            count_visit()
            url, = arguments
            if url not in self.snapshots:
                raise AssertionError(f"Unexpected browser navigation to {url}")
            self.urls[browser.session] = url
            return {"url": url}
        if command == "eval":
            url = self.urls[browser.session]
            page = self.snapshots[url]
            script, = arguments
            if "const values = (({}));" in script:
                return {"result": json.dumps({"url": url, "status": 200})}
            if (
                ("adapterFixture" in script) != ("records" in page)
                or ("adapterDetailFixture" in script) != ("published_at" in page)
            ):
                raise AssertionError(f"Wrong page reader for {url}")
            return {"result": json.dumps({"url": url, "status": 200, **page})}
        if command == "close":
            self.urls.pop(browser.session, None)
            return {}
        raise AssertionError(f"Unexpected browser command {command}")


class WebsiteAdapterIntegrationTests(unittest.TestCase):
    def fetcher(self, *feeds):
        fetcher = RSSFetcher(list(feeds), timezone="Asia/Shanghai", browser_config={"interval": 0})
        self.addCleanup(fetcher.session.close)
        return fetcher

    def test_one_module_serves_same_entry_url_across_channel_ids_and_keeps_early_stop(self):
        feeds = (channel("first-id", ENTRY), channel("renamed-id", ENTRY))
        fetcher = self.fetcher(*feeds)
        newer = record("newer", "2026-12-01")
        cutoff = record("boundary", "2026-10-14T01:04:00+08:00")
        driver = BrowserFixture({
            ENTRY: {"records": [newer, cutoff], "next_page": SECOND_PAGE},
            SECOND_PAGE: {
                "records": [record("old", "2026-10-13"), record("older", "2026-10-12")],
                "next_page": THIRD_PAGE,
            },
        })

        with (
            install_adapter(ADAPTER_SOURCE),
            patch.object(AgentBrowser, "_run", autospec=True, side_effect=driver) as run,
        ):
            try:
                for feed in feeds:
                    with self.subTest(channel_id=feed.id):
                        items, problem = fetcher.fetch_feed(feed, now=NOW)
                        self.assertEqual([item.url for item in items], [newer["url"], cutoff["url"]])
                        self.assertEqual(fetcher.browser.listing_stop_reason, "window_covered_inferred")
                        self.assertEqual(fetcher.visit_stats[("website", feed.id)]["visits"], 2)
                        self.assertIsNone(problem)
            finally:
                fetcher.browser.close()

        opens = [command.args for command in run.call_args_list if command.args[1] == "open"]
        self.assertEqual([url for _, _, url in opens], [ENTRY, SECOND_PAGE] * 2)
        self.assertEqual(len({browser.session for browser, _, _ in opens}), 2)

    def test_adapter_failure_preserves_known_records_and_does_not_affect_next_channel(self):
        broken = channel("broken", ENTRY)
        generic = channel("generic", GENERIC_ENTRY)
        fetcher = self.fetcher(broken, generic)
        special = record("verified-before-error", "2026-12-07")
        ordinary = record("generic-verified", "2026-12-08")
        driver = BrowserFixture({
            ENTRY: {"records": [special], "next_page": SECOND_PAGE},
            GENERIC_ENTRY: {
                "html": "",
                "articles": [ordinary],
                "article_scope": "semantic",
                "articles_scoped": True,
                "entries": [{
                    "id": 1, "kind": "element", "href": "", "selector": ".next", "label": "Next",
                    "enabled": False, "rel": "next", "group": [], "current": "", "markup": "button",
                }],
            },
        })
        failing = ADAPTER_SOURCE.replace("session.open(next_page)", 'raise RuntimeError("pagination broke")')

        with (
            install_adapter(failing),
            patch.object(AgentBrowser, "_run", autospec=True, side_effect=driver) as run,
            patch("trendradar.crawler.rss.fetcher.get_configured_time", return_value=NOW),
            patch("trendradar.crawler.rss.fetcher.report_task") as progress,
        ):
            result = fetcher.fetch_all()

        self.assertEqual(result.failed_ids, [broken.id])
        self.assertEqual([item.url for item in result.items[broken.id]], [special["url"]])
        self.assertEqual([item.url for item in result.items[generic.id]], [ordinary["url"]])
        self.assertEqual(result.visit_stats[("website", broken.id)]["visits"], 1)
        self.assertEqual(result.visit_stats[("website", generic.id)]["visits"], 1)
        outcomes = {event.args[1]: event for event in progress.call_args_list if event.args[3] != "running"}
        self.assertEqual(outcomes[broken.id].args[3], "partial")
        self.assertEqual(outcomes[generic.id].args[3], "finished")
        self.assertIn("适配器", outcomes[broken.id].kwargs["error"])
        opens = [command.args[0] for command in run.call_args_list if command.args[1] == "open"]
        self.assertEqual(len(opens), 2)
        self.assertIsNot(opens[0], opens[1])

    def test_ad_hoc_cli_uses_adapter_without_a_catalog_channel(self):
        from trendradar.__main__ import _export_website

        today = datetime.now(NOW.tzinfo).date().isoformat()
        listed = record("ad-hoc", today)
        spa_record = {**record("spa-article", today), "url": SPA_DETAIL}
        driver = BrowserFixture({
            ENTRY: {"records": [spa_record], "next_page": SECOND_PAGE},
            SECOND_PAGE: {"records": [listed], "end_confirmed": True},
        })
        args = Namespace(
            collect_website=ENTRY, days=3, max_visits=None, article_path=None, article_date_format=None,
            article_timezone=None, listing_selector=None, listing_item_selector=None,
            listing_date_selector=None, listing_newest_first=None, next_page_selector=None,
            include_content=False, published_selector=None, content_selector=None,
        )
        config = {
            "RSS": {"FEEDS": [
                {"kind": "website", "url": ENTRY.replace("#/archive", "#/other"), "max_visits": 1},
                {"kind": "website", "url": GENERIC_ENTRY, "max_visits": 1},
            ], "BROWSER": {"interval": 0}},
            "TIMEZONE": "Asia/Shanghai",
            "COLLECTION_MAX_VISITS": 3,
        }
        stdout = StringIO()
        with (
            install_adapter(ADAPTER_SOURCE),
            patch.object(AgentBrowser, "_run", autospec=True, side_effect=driver),
            patch("trendradar.__main__.load_config", return_value=config),
            redirect_stdout(stdout),
            redirect_stderr(StringIO()),
        ):
            status = _export_website(args)

        result = json.loads(stdout.getvalue())
        self.assertEqual(status, 0)
        self.assertTrue(result["complete"])
        self.assertEqual(result["stop_reason"], "listing_exhausted")
        self.assertEqual(result["visit_stats"]["limit"], 3)
        self.assertEqual(result["visit_stats"]["visits"], 2)
        self.assertEqual([item["url"] for item in result["articles"]], [SPA_DETAIL, listed["url"]])

    def test_optional_detail_reader_recovers_a_date_in_an_independent_browser_session(self):
        feed = channel("custom-detail", ENTRY)
        fetcher = self.fetcher(feed)
        listed = {**record("detail", ""), "url": SPA_DETAIL}
        published = "2026-12-02T12:04:00+08:00"
        driver = BrowserFixture({
            ENTRY: {"records": [listed], "end_confirmed": True},
            SPA_DETAIL: {"title": "Detail title", "published_at": published},
        })
        source = ADAPTER_SOURCE.rsplit("\n\ndef create_adapter", 1)[0] + """

from trendradar.crawler.article import ParsedArticle


class DetailAdapter(Adapter):
    def read_detail(self, session):
        result = session.read("({url: location.href, adapterDetailFixture: true})")
        return ParsedArticle(result["title"], result["url"], result["published_at"])


def create_adapter():
    return DetailAdapter()
"""
        with (
            install_adapter(source),
            patch.object(AgentBrowser, "_run", autospec=True, side_effect=driver) as run,
        ):
            items, problem = fetcher.fetch_feed(feed, now=NOW)

        self.assertIsNone(problem)
        self.assertEqual([(item.url, item.title, item.published_at) for item in items], [
            (SPA_DETAIL, "Detail title", published),
        ])
        opens = [command.args for command in run.call_args_list if command.args[1] == "open"]
        self.assertEqual([url for _, _, url in opens], [ENTRY, SPA_DETAIL])
        self.assertEqual(len({browser.session for browser, _, _ in opens}), 2)
        self.assertEqual(fetcher.visit_stats[("website", feed.id)]["visits"], 2)
