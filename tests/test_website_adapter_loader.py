"""Test exact URL binding and local adapter loading."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from trendradar.crawler.agent_browser import adapters
from trendradar.crawler.agent_browser.adapter_loader import (
    adapter_module_name,
    canonical_entry_url,
    load_website_adapter,
)
from trendradar.crawler.agent_browser.browser_policy import BrowserError


class WebsiteAdapterLoaderTests(unittest.TestCase):
    def test_binding_normalizes_only_the_authority_and_empty_path(self):
        base = "https://www.stcn.com/ipo/xinpi.html"
        name = "url_dabcfef7a7de30c9e013b4a8e38f25b03bf04712cdaa26412376c11266fe0e76"
        self.assertEqual(adapter_module_name(base), name)
        self.assertEqual(adapter_module_name("HTTPS://WWW.STCN.COM:443/ipo/xinpi.html"), name)
        self.assertEqual(canonical_entry_url("https://[2001:DB8::1]:444"), "https://[2001:db8::1]:444/")
        self.assertEqual(canonical_entry_url("https://www.stcn.com?c=1#/list"), "https://www.stcn.com/?c=1#/list")

        routed = base + "?c=1&c=2#/list"
        for other in (
            base + "?c=2&c=1#/list",
            base + "?c=1&c=2#/another",
            base + "?c=1&c=2",
            base + "?c=1&c=%32#/list",
            base + "/?c=1&c=2#/list",
            "https://www.stcn.com:444/ipo/xinpi.html?c=1&c=2#/list",
        ):
            with self.subTest(other=other):
                self.assertNotEqual(adapter_module_name(routed), adapter_module_name(other))

    def test_rejects_unusable_entry_urls(self):
        for url in (
            "http://example.org/list", "https://", "https://example.org:invalid",
            "https://user:password@example.org/list", "//example.org/list",
        ):
            with self.subTest(url=url), self.assertRaises(BrowserError):
                adapter_module_name(url)

    def write_adapter(self, path, url, content):
        name = adapter_module_name(url)
        (Path(path) / (name + ".py")).write_text(content, encoding="utf-8")
        self.addCleanup(sys.modules.pop, f"{adapters.__name__}.{name}", None)

    def test_named_module_is_used_for_only_its_entry_and_creates_new_instances(self):
        url = "https://publisher.example.org/list?channel=notices#/disclosure"
        with tempfile.TemporaryDirectory() as path, patch.object(adapters, "__path__", [path]):
            self.write_adapter(
                path, url,
                "class Adapter:\n"
                "    def open(self): pass\n"
                "    def read(self): pass\n"
                "    def advance(self): pass\n\n"
                "def create_adapter():\n"
                "    return Adapter()\n",
            )
            first = load_website_adapter(url)
            second = load_website_adapter(url)
            self.assertEqual(type(first).__name__, "Adapter")
            self.assertIs(type(first), type(second))
            self.assertIsNot(first, second)
            self.assertIsNone(load_website_adapter(url.replace("notices", "filings")))

    def test_matching_module_errors_are_reported(self):
        with tempfile.TemporaryDirectory() as path, patch.object(adapters, "__path__", [path]):
            for case, content, cause in (
                ("dependency", "import trendradar_missing_adapter_dependency\n", ModuleNotFoundError),
                ("missing-factory", "x = 1\n", TypeError),
                ("factory-failure", "def create_adapter(): raise RuntimeError('failed')\n", RuntimeError),
                ("invalid-interface", "def create_adapter(): return object()\n", TypeError),
            ):
                url = "https://publisher.example.org/" + case
                self.write_adapter(path, url, content)
                with self.subTest(case=case), self.assertRaises(BrowserError) as error:
                    load_website_adapter(url)
                self.assertIsInstance(error.exception.__cause__, cause)


if __name__ == "__main__":
    unittest.main()
