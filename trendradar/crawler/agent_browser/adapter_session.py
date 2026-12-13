"""Offer the browser operations used by trusted, repository-owned adapters."""

from urllib.parse import urljoin

from trendradar.core.visit_budget import count_visit

from .browser_policy import BrowserError, RestrictedPage, _on_site, _public_address


_PAGE_CONTEXT = """
    url: location.href,
    title: document.title,
    status: performance.getEntriesByType('navigation')[0]?.responseStatus || 0,
"""


class AdapterSession:
    """Keep adapter navigation anchored to the configured publisher URL."""

    def __init__(self, browser, entry_url: str):
        self._origin = _public_address(entry_url)
        if not self._origin or self._origin.scheme != "https":
            raise BrowserError("适配器入口须使用 HTTPS 地址")
        self._browser = browser
        self._entry_url = entry_url
        self._current_url = None

    @property
    def current_url(self) -> str | None:
        """The current URL reported by the last successful browser validation."""
        return self._current_url

    def _check_url(self, url: str) -> None:
        if not isinstance(url, str) or not _on_site(url, self._origin):
            raise RestrictedPage("适配器页面须位于发布入口所属站点")

    def open(self, url: str | None = None) -> str:
        """Open the entry page or another HTTPS page on the same site and port."""
        if url is None:
            target = self._entry_url
        else:
            target = urljoin(self._current_url or self._entry_url, url)
        self._check_url(target)
        self._current_url = None
        final_url = self._browser._navigate(target)
        self._check_url(final_url)
        return self._read("({})")["url"]

    def read(self, expression: str) -> dict:
        """Read a JavaScript object expression and attach verified page context."""
        if self._current_url is None:
            raise BrowserError("适配器须先打开发布入口")
        return self._read(expression)

    def _read(self, expression: str) -> dict:
        source = f"""(() => {{
            const values = ({expression});
            if (!values || typeof values !== "object" || Array.isArray(values))
                throw new Error("Adapter expression must return an object");
            return JSON.stringify({{ ...values, {_PAGE_CONTEXT} }});
        }})()"""
        page = self._browser._read_page(self._origin.hostname, source, detect_challenge=True)
        self._check_url(page["url"])
        self._current_url = page["url"]
        return page

    def _prepare_action(self) -> None:
        self.read("({})")
        self._browser._pace_navigation(self._origin.hostname)

    def click(self, selector: str) -> None:
        """Activate a listing control, including positioning it in the viewport."""
        self._prepare_action()
        self._browser._run("scrollintoview", selector)
        # AgentBrowser already counts the click as one visit.
        self._browser._run("click", selector)

    def fill(self, selector: str, value: str) -> None:
        """Set an input value and account for any associated page load."""
        self._prepare_action()
        count_visit()
        self._browser._run("fill", selector, value)

    def select(self, selector: str, value: str) -> None:
        """Set a dropdown value and account for any associated page load."""
        self._prepare_action()
        count_visit()
        self._browser._run("select", selector, value)

    def scroll_into_view(self, selector: str) -> None:
        """Reveal an element that may cause an infinite listing to load."""
        self._prepare_action()
        count_visit()
        self._browser._run("scrollintoview", selector)

    def scroll_to_end(self) -> None:
        """Scroll the main document to the end as a single visit."""
        self._prepare_action()
        count_visit()
        self.read("(() => { window.scrollTo(0, document.documentElement.scrollHeight); return {}; })()")
