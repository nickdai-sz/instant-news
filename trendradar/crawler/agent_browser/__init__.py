"""Web publication collection with Agent Browser."""

from .browser import AgentBrowser
from .browser_policy import BrowserError, RestrictedPage
from .website_collection import WebsiteCollector

__all__ = ["AgentBrowser", "BrowserError", "RestrictedPage", "WebsiteCollector"]
