import json
import unittest
from subprocess import CompletedProcess
from unittest.mock import Mock, call, patch
from urllib.parse import urlsplit

from trendradar.crawler.agent_browser import AgentBrowser, BrowserError, RestrictedPage
from trendradar.crawler.agent_browser.browser_policy import _source_allowed_hosts
from trendradar.crawler.agent_browser.pagination import _advance, pagination_end_confirmed, resolve_next_page


def control(label, *, group=(1,), current="", enabled=True, rel=""):
    return {
        "id": 1, "kind": "element", "href": "", "selector": "#button",
        "label": label, "group": group, "current": current, "enabled": enabled,
        "rel": rel, "markup": "button", "selected": False,
    }


class GenericBrowserTests(unittest.TestCase):
    def test_resource_scope_respects_public_and_shared_hosting_suffixes(self):
        self.assertEqual(_source_allowed_hosts("www.publisher.co.uk"), "*.publisher.co.uk")
        self.assertEqual(_source_allowed_hosts("www.project.github.io"), "*.project.github.io")
        self.assertNotIn("*", _source_allowed_hosts("github.io"))
        self.assertNotIn("*", _source_allowed_hosts("127.0.0.1"))
        self.assertEqual(
            _source_allowed_hosts("www.publisher.co.uk", ("cdn.example.net", "bad.example,other.example")),
            "*.publisher.co.uk,cdn.example.net",
        )
        with self.assertRaises(BrowserError):
            _source_allowed_hosts("www.publisher.co.uk,another.org")

    def test_changing_publisher_restarts_only_its_browser_session(self):
        browser = AgentBrowser("browser", hosts=("www.publisher.co.uk", "www.other.org"), interval=0)

        def run_command(arguments, **kwargs):
            data = {"url": arguments[-1]} if arguments[-2] == "open" else {}
            return CompletedProcess(arguments, 0, json.dumps({"success": True, "data": data}))

        with patch("trendradar.crawler.agent_browser.browser.subprocess.run", side_effect=run_command) as run:
            try:
                browser._navigate("https://www.publisher.co.uk/releases")
                first_session = browser.session
                browser._navigate("https://www.other.org/publications")
                self.assertNotEqual(browser.session, first_session)
                self.assertEqual(set(browser.last_navigation), {"www.publisher.co.uk", "www.other.org"})
                commands = [record.args[0] for record in run.call_args_list]
                self.assertEqual([command[command.index("--allowed-domains") + 1] for command in commands], [
                    "*.publisher.co.uk", "*.publisher.co.uk", "*.other.org",
                ])
                self.assertEqual(commands[1][-1], "close")
            finally:
                browser.close()

    def test_allowed_resource_domain_is_not_a_valid_navigation_target(self):
        browser = AgentBrowser("browser", hosts=("www.publisher.co.uk",), interval=0)
        for url in ("https://static.publisher.co.uk/paper", "https://www.publisher.co.uk:8443/paper"):
            with self.subTest(url=url), patch.object(browser, "_run", return_value={"url": url}):
                try:
                    with self.assertRaises(RestrictedPage):
                        browser._navigate("https://www.publisher.co.uk/releases")
                    self.assertEqual(browser._allowed_domains, "*.publisher.co.uk")
                finally:
                    browser.close()

    def test_discovered_pagination_button_is_scrolled_into_view(self):
        browser = Mock()
        origin = urlsplit("https://publisher.example/releases")
        _advance(browser, origin, origin.geturl(), (control("下一页"),))
        self.assertEqual(browser._run.call_args_list, [
            call("scrollintoview", "#button"), call("click", "#button"),
        ])

    def test_unlabelled_next_arrow_is_used_within_the_same_pager(self):
        marker = control("15", current="page")
        next_number = {**control("16"), "id": 2}
        arrow = {**control(""), "id": 3, "markup": "span next"}
        page = {
            "entries": [marker, next_number, arrow],
            "groups": [{"id": 1, "markup": "div pagination", "text": "14 15 16"}],
        }
        self.assertEqual(resolve_next_page(page), (arrow,))

    def test_pagination_end_requires_page_evidence(self):
        group = {"id": 1, "markup": "nav pagination", "text": "共 3 页"}
        self.assertFalse(pagination_end_confirmed({}))
        self.assertFalse(pagination_end_confirmed({"entries": [control("下一页", enabled=False)]}))
        self.assertTrue(pagination_end_confirmed({
            "entries": [control("下一页", enabled=False)], "groups": [group],
        }))
        self.assertFalse(pagination_end_confirmed({
            "entries": [control("2", current="page"), control("下一页", enabled=False)],
            "groups": [group],
        }))
        final_page = {"entries": [control("3", current="page")], "groups": [group]}
        self.assertTrue(pagination_end_confirmed(final_page))
        decider = Mock()
        self.assertIsNone(resolve_next_page(final_page, decider=decider))
        decider.assert_not_called()

        # A JS-only next arrow can look clickable despite a declared last page.
        final_page["entries"].append({**control("下一页"), "id": 2, "href": "javascript:;"})
        self.assertTrue(pagination_end_confirmed(final_page))
        final_page["entries"].append({**control("4"), "id": 3})
        self.assertFalse(pagination_end_confirmed(final_page))
