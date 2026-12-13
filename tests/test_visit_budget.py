import json
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from requests import Response

from trendradar.core.visit_budget import load_visit_stats, save_visit_stats
from trendradar.crawler.rss.fetcher import RSSFeedConfig, RSSFetcher
from trendradar.crawler.search.base import SearchTopicConfig
from trendradar.crawler.search.fetcher import WebSearchFetcher
from trendradar.crawler.search.providers.deepseek import DeepSeekSearchProvider


def response(request, status=200, content="", **headers):
    result = Response()
    result.status_code, result.url, result.request = status, request.url, request
    result.headers.update(headers)
    result._content = content.encode()
    return result


class VisitBudgetTests(unittest.TestCase):
    def test_rss_redirect_is_stopped_and_next_feed_has_its_own_limit(self):
        feeds = [
            RSSFeedConfig("redirect", "Redirect", "https://example.org/feed-redirect", max_visits=1),
            RSSFeedConfig("ok", "OK", "https://example.org/feed", max_visits=1),
        ]
        requests = []

        def reply(request, **_):
            requests.append(request.url)
            if request.url.endswith("feed-redirect"):
                return response(request, 302, Location="/unvisited")
            return response(request, content="<rss><channel><title>Example</title></channel></rss>")

        with patch("requests.adapters.HTTPAdapter.send", side_effect=reply):
            result = RSSFetcher(feeds, request_interval=0).fetch_all()

        self.assertEqual(requests, [feed.url for feed in feeds])
        self.assertEqual(result.failed_ids, ["redirect"])
        self.assertEqual(result.items, {"ok": []})
        self.assertEqual(result.visit_stats[("rss", "redirect")], {"visits": 1, "limit": 1, "limit_reached": True})
        self.assertEqual(result.visit_stats[("rss", "ok")], {"visits": 1, "limit": 1, "limit_reached": False})

    def test_website_keeps_fetched_articles_when_the_next_detail_would_exceed_limit(self):
        feed = RSSFeedConfig(
            "site", "Site", "https://example.org/news/", kind="website",
            article_path=r"/news/\d+", max_visits=2,
        )
        listing = '<a href="/news/1">第一篇</a><a href="/news/2">第二篇</a>'
        article = ('<article><h1>第一篇</h1><time datetime="2026-12-11">12 月 11 日</time>'
                   '<p>这是足够长的公开新闻原文，用于验证第一页的正文是否保留。</p></article>')
        opened = []

        def execute(argv, **_):
            if argv[-2] == "open":
                opened.append(argv[-1])
                data = {"url": argv[-1]}
            elif argv[-2] == "eval":
                data = {"result": json.dumps({
                    "url": opened[-1], "status": 200, "html": listing if len(opened) == 1 else article,
                })}
            else:
                data = {}
            return CompletedProcess(argv, 0, stdout=json.dumps({"success": True, "data": data}))

        with (
            patch("trendradar.crawler.agent_browser.browser.subprocess.run", side_effect=execute),
            patch("trendradar.crawler.agent_browser.browser.PublicNetworkProxy"),
        ):
            result = RSSFetcher([feed], browser_config={"interval": 0}).fetch_all()

        self.assertEqual(opened, [feed.url, feed.url + "1"])
        self.assertEqual(result.failed_ids, ["site"])
        self.assertEqual([article.title for article in result.items["site"]], ["第一篇"])
        self.assertTrue(result.visit_stats[("website", "site")]["limit_reached"])

    def test_search_limit_skips_remaining_queries_and_prevents_retry_with_no_quota(self):
        topics = [
            SearchTopicConfig("first", "First", ["one", "two"], max_visits=1),
            SearchTopicConfig("retry", "Retry", ["three"], max_visits=1),
        ]
        fetcher = WebSearchFetcher({"REQUEST_INTERVAL": 0, "FRESHNESS_DAYS": 0}, topics)
        provider = DeepSeekSearchProvider({"api_key": "example", "api_base": "https://example.org"})
        sent = []

        def reply(request, **_):
            sent.append(json.loads(request.body)["query"])
            if len(sent) == 1:
                return response(request, content=json.dumps({"results": [
                    {"title": "原文", "url": "https://example.org/article"},
                ]}))
            return response(request, 429)

        with (
            patch.object(fetcher, "_get_provider", return_value=provider),
            patch("requests.adapters.HTTPAdapter.send", side_effect=reply),
            patch("trendradar.crawler.search.providers.deepseek.time.sleep") as retry_delay,
        ):
            result = fetcher.fetch_all()

        self.assertEqual(sent, ["one", "three"])
        retry_delay.assert_not_called()
        self.assertEqual(result.failed_ids, ["first", "retry"])
        self.assertEqual([item.title for item in result.items["first"]], ["原文"])
        self.assertTrue(all(row == {"visits": 1, "limit": 1, "limit_reached": True} for row in result.visit_stats.values()))

    def test_last_visit_keeps_the_limit_used_in_that_run(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.assertEqual(load_visit_stats(folder), {})
            key = ("website", "observed")
            first = {"visits": 3, "limit": 3, "limit_reached": True}
            latest = {"visits": 1, "limit": 5, "limit_reached": False}
            save_visit_stats(folder, {key: first}, "2026-12-12T22:00:00+08:00")
            save_visit_stats(folder, {key: latest}, "2026-12-12T22:01:00+08:00")
            self.assertEqual(load_visit_stats(folder), {key: {**latest, "collected_at": "2026-12-12T22:01:00+08:00"}})
