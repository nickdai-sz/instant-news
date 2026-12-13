import os
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from trendradar.core.loader import load_config
from trendradar.crawler.agent_browser import AgentBrowser
from trendradar.crawler.agent_browser.crawl4ai_worker import BrowserWorker
from trendradar.crawler.rss.fetcher import RSSFetcher


class Crawl4AIGlobalConfigTests(unittest.TestCase):
    def assert_listing_transport(self, browser, ai_config):
        page = {"url": "https://example.org/news/", "raw_markdown": "[公告一](https://example.org/news/1)"}
        expected_items = [{"title": "公告一", "url": "https://example.org/news/1", "published": "2026-12-13"}]
        with patch.object(browser, "_run", return_value={"items": expected_items}) as run:
            self.assertEqual(browser._collector.listing_decider(page), expected_items)
        command, settings, instruction, content, schema, required_key, max_tokens = run.call_args.args
        self.assertEqual(command, "llm")
        self.assertEqual(settings["provider"], ai_config["MODEL"])
        self.assertEqual(settings["base_url"], ai_config["API_BASE"])
        self.assertEqual(settings["api_token"], ai_config["API_KEY"])
        self.assertEqual(settings["timeout"], ai_config["TIMEOUT"])
        self.assertIn("公告一", content)
        self.assertEqual(required_key, "items")
        self.assertEqual(max_tokens, 1800)

    def test_website_uses_global_model_overrides_in_listing_and_detail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "ai.key").write_text("mock-global-key\n", encoding="utf-8")
            (root / "ai.key").chmod(0o600)
            config_path = root / "config.yaml"
            config_path.write_text(
                "ai:\n"
                "  model: deepseek/example-file-model\n"
                "  api_base: https://model-file.example/v1\n"
                "  api_key_file: ai.key\n"
                "rss:\n"
                "  browser:\n"
                "    llm:\n"
                "      enabled: true\n"
                "      provider: openai/unused-local-model\n"
                "      api_token_env: UNUSED_LOCAL_KEY\n"
                "      base_url: https://unused-local.example/v1\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {
                "AI_MODEL": "openai/example-global-model",
                "AI_API_BASE": "https://model-global.example/v1",
                "AI_TIMEOUT": "37",
                "UNUSED_LOCAL_KEY": "mock-unused-key",
            }, clear=True), redirect_stdout(StringIO()):
                config = load_config(str(config_path))

        ai = config["AI"]
        self.assertEqual(ai["MODEL"], "openai/example-global-model")
        self.assertEqual(ai["API_BASE"], "https://model-global.example/v1")
        self.assertEqual(ai["API_KEY"], "mock-global-key")
        self.assertEqual(ai["TIMEOUT"], 37)
        fetcher = RSSFetcher.from_config({
            "feeds": [{"id": "public", "name": "public", "url": "https://example.org/news/", "kind": "website"}],
            "browser": config["RSS"]["BROWSER"],
        }, ai_config=ai)
        self.addCleanup(fetcher.session.close)
        self.addCleanup(fetcher.browser.close)
        self.assert_listing_transport(fetcher.browser, ai)

        detail_browser = fetcher.browser._new_detail_browser()
        self.addCleanup(detail_browser.close)
        detail_page = {"url": "https://example.org/news/1", "markdown": "发布时间 2026-12-13\n\n正文内容"}
        result = {"article": True, "title": "公告一", "published_at": "2026-12-13", "author": None}
        with patch.object(detail_browser, "_run", return_value=result) as run:
            selected = fetcher.browser._collector.detail_decider(detail_browser, detail_page)
        self.assertEqual(selected["published_at"], "2026-12-13")
        command, settings, *_ = run.call_args.args
        self.assertEqual(command, "llm")
        self.assertEqual(settings["provider"], ai["MODEL"])
        self.assertEqual(settings["api_token"], ai["API_KEY"])

    def test_disabled_or_empty_global_model_keeps_browser_collection_available_without_llm(self):
        for enabled, model in ((False, "openai/example-global-model"), (True, "")):
            with self.subTest(enabled=enabled, model=model):
                browser = AgentBrowser(
                    llm_config={"enabled": enabled, "provider": "openai/unused-local-model"},
                    ai_config={"MODEL": model},
                )
                self.assertIsNone(browser._collector.listing_decider)
                self.assertIsNone(browser._collector.detail_decider)

    def test_cli_supplies_global_ai_config(self):
        from trendradar.__main__ import _export_website

        args = Namespace(
            collect_website="https://example.org/news/", days=1, max_visits=8,
            article_date_format=None, article_timezone=None,
            listing_newest_first=None,
        )
        ai = {"MODEL": "openai/example-global-model", "API_KEY": "mock-global-key"}
        config = {"AI": ai, "RSS": {"BROWSER": {"llm": {"enabled": True}}}}
        with (
            patch("trendradar.__main__.load_config", return_value=config),
            patch("trendradar.crawler.agent_browser.AgentBrowser") as build_browser,
            redirect_stdout(StringIO()),
        ):
            browser = build_browser.return_value
            browser.fetch.return_value = []
            browser.listing_error = None
            browser.listing_pages = 0
            browser.listing_links = 0
            browser.listing_exhausted = True
            browser.listing_stop_reason = "end_of_listing"
            self.assertEqual(_export_website(args), 0)
        self.assertIs(build_browser.call_args.kwargs["ai_config"], ai)


class Crawl4AIGlobalWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_strategy_receives_global_auth_and_model(self):
        worker = BrowserWorker(20)
        worker.page = SimpleNamespace(url="https://example.org/news/")
        config = Mock()
        strategy = Mock()
        strategy.return_value.arun = AsyncMock(return_value=[{"items": [{"title": "A", "url": "https://example.org/1"}]}])
        with patch.dict(sys.modules, {"crawl4ai": SimpleNamespace(LLMConfig=config, LLMExtractionStrategy=strategy)}):
            result = await worker._extract_with_llm(
                {
                    "provider": "openai/example-global-model", "api_token": "mock-global-key",
                    "base_url": "https://model-global.example/v1", "timeout": 37,
                },
                "Extract items.",
                "[A](https://example.org/1)",
                {"type": "object", "required": ["items"]},
                "items",
                1800,
            )

        self.assertEqual(result, {"items": [{"title": "A", "url": "https://example.org/1"}]})
        self.assertEqual(config.call_args.kwargs["provider"], "openai/example-global-model")
        self.assertEqual(config.call_args.kwargs["api_token"], "mock-global-key")
        self.assertEqual(config.call_args.kwargs["base_url"], "https://model-global.example/v1")
        self.assertEqual(strategy.call_args.kwargs["extra_args"]["timeout"], 37)
