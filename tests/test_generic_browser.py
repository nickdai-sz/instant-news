import unittest
from unittest.mock import Mock, call, patch
from urllib.parse import urlsplit

from trendradar.crawler.agent_browser import AgentBrowser, BrowserError, RestrictedPage
from trendradar.crawler.agent_browser.pagination import _advance, pagination_end_confirmed, resolve_next_page


def control(label, *, group=(1,), current="", enabled=True, rel=""):
    return {
        "id": 1, "kind": "element", "href": "", "selector": "#button",
        "label": label, "group": group, "current": current, "enabled": enabled,
        "rel": rel, "markup": "button",
    }


class GenericBrowserTests(unittest.TestCase):
    def test_open_page_starts_crawl4ai_session_directly(self):
        browser = AgentBrowser(interval=0)
        url = "https://publisher.example/news"
        with patch("trendradar.crawler.agent_browser.browser.Crawl4AISession") as session:
            session.return_value.run.return_value = {"url": url, "status": 200, "title": "News", "markdown": "Body"}
            try:
                page = browser._open_page(url, include_controls=True)
                self.assertEqual(page["url"], url)
                session.assert_called_once_with(timeout=12)
                session.return_value.run.assert_called_once_with("open", url, True)
            finally:
                browser.close()
            session.return_value.run.assert_called_with("close")

    def test_off_site_redirect_raises_restricted_page(self):
        browser = AgentBrowser(interval=0)
        for url in ("https://static.publisher.co.uk/paper", "https://www.publisher.co.uk:8443/paper"):
            with self.subTest(url=url), patch.object(browser, "_run", return_value={"url": url, "status": 200}):
                try:
                    with self.assertRaises(RestrictedPage):
                        browser._open_page("https://www.publisher.co.uk/releases")
                finally:
                    browser.close()

    def test_challenge_or_403_raises_restricted_page(self):
        browser = AgentBrowser(interval=0)
        for payload in (
            {"url": "https://publisher.example/news", "status": 403, "title": "Forbidden"},
            {"url": "https://publisher.example/news", "status": 200, "title": "Just a moment..."},
        ):
            with self.subTest(payload=payload), patch.object(browser, "_run", return_value=payload):
                with self.assertRaises(RestrictedPage):
                    browser._open_page("https://publisher.example/news")

    def test_discovered_pagination_button_is_scrolled_into_view(self):
        browser = Mock()
        origin = urlsplit("https://publisher.example/releases")
        _advance(browser, origin, origin.geturl(), (control("下一页"),))
        self.assertEqual(browser._run.call_args_list, [
            call("scrollintoview", "#button"), call("click", "#button"),
        ])
        browser._read_current.assert_called_once_with(origin.hostname, include_controls=True)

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

        final_page["entries"].append({**control("下一页"), "id": 2, "href": "javascript:;"})
        self.assertTrue(pagination_end_confirmed(final_page))
        final_page["entries"].append({**control("4"), "id": 3})
        self.assertFalse(pagination_end_confirmed(final_page))

    def test_non_standard_pagination_falls_back_to_llm_decider(self):
        custom_next = {**control("更多公告", group=(9,)), "id": 7, "markup": "a fy-btn"}
        page = {
            "url": "https://publisher.example/releases",
            "entries": [custom_next],
            "groups": [{"id": 9, "markup": "div fy-bar", "text": "更多公告"}],
        }
        decider = Mock(return_value={"control": 7})
        self.assertEqual(resolve_next_page(page, decider=decider), (custom_next,))
        decider.assert_called_once_with(page)
