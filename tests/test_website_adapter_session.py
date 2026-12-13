import json
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from trendradar.core.visit_budget import VisitBudget, VisitLimitReached
from trendradar.crawler.agent_browser import AgentBrowser, BrowserError, RestrictedPage
from trendradar.crawler.agent_browser.adapter_session import AdapterSession


class AdapterSessionTests(unittest.TestCase):
    def setUp(self):
        self.browser = AgentBrowser("browser", interval=0)
        self.page = {"url": "", "title": "发布列表", "status": 200}
        self.commands = []

        def run_command(arguments, **kwargs):
            offset = arguments.index("--args") + 2
            action, *options = arguments[offset:]
            self.commands.append((action, *options))
            if action == "open":
                self.page["url"] = options[0]
                data = {"url": options[0]}
            elif action == "eval":
                data = {"result": json.dumps(self.page)}
            else:
                data = {}
            return CompletedProcess(arguments, 0, json.dumps({"success": True, "data": data}))

        runner = patch("trendradar.crawler.agent_browser.browser.subprocess.run", side_effect=run_command)
        proxy = patch("trendradar.crawler.agent_browser.browser.PublicNetworkProxy")
        runner.start()
        proxy.start()
        self.addCleanup(runner.stop)
        self.addCleanup(proxy.stop)
        self.addCleanup(self.browser.close)
        self.session = AdapterSession(self.browser, "https://publisher.example:8443/disclosures/index")

    def test_blocks_another_origin_and_resolves_a_relative_url(self):
        self.assertIsNone(self.session.current_url)
        with self.assertRaises(BrowserError):
            self.session.read("({})")
        for url in (
            "https://publisher.example/next",
            "https://another.example:8443/next",
            "http://publisher.example:8443/next",
        ):
            with self.subTest(url=url), self.assertRaises(RestrictedPage):
                self.session.open(url)
        self.assertEqual(self.commands, [])

        self.assertEqual(self.session.open(), "https://publisher.example:8443/disclosures/index")
        self.assertEqual(self.session.open("next"), "https://publisher.example:8443/disclosures/next")
        self.assertEqual(self.session.current_url, "https://publisher.example:8443/disclosures/next")
        self.page["url"] = "https://publisher.example/disclosures/next"
        with self.assertRaises(RestrictedPage):
            self.session.read("({})")

    def test_counts_navigation_and_actions_that_can_load_results(self):
        budget = VisitBudget(6)
        with budget.activate():
            self.session.open()
            self.session.read("({})")
            self.assertEqual(budget.count, 1)
            self.session.click("#next")
            self.assertEqual(budget.count, 2)
            self.session.fill("#date", "2026-12-13")
            self.session.select("#category", "official")
            self.session.scroll_into_view("#more")
            self.session.scroll_to_end()
            with self.assertRaises(VisitLimitReached):
                self.session.click("#next")

        self.assertEqual(budget.summary(), {"visits": 6, "limit": 6, "limit_reached": True})
        actions = [command for command in self.commands if command[0] != "eval"]
        self.assertEqual(actions, [
            ("open", "https://publisher.example:8443/disclosures/index"),
            ("scrollintoview", "#next"), ("click", "#next"), ("fill", "#date", "2026-12-13"),
            ("select", "#category", "official"), ("scrollintoview", "#more"),
        ])
        self.assertTrue(any("window.scrollTo" in args[0] for action, *args in self.commands if action == "eval"))

    def test_rejects_access_restrictions_before_interacting_with_the_page(self):
        self.session.open()
        self.page["status"] = 429
        with self.assertRaises(RestrictedPage):
            self.session.click("#next")
        self.assertFalse(any(action == "click" for action, *_ in self.commands))
