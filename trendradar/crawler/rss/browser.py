"""Compatibility imports for the Agent Browser package."""

from ..agent_browser.browser import AgentBrowser, PAGE_SNAPSHOT
from ..agent_browser.browser import subprocess as subprocess
from ..agent_browser.browser import time as time
from ..agent_browser.browser_policy import BrowserError, RestrictedPage
from ..agent_browser.browser_policy import _on_site as _on_site
from ..agent_browser.browser_policy import _public_address as _public_address
from ..agent_browser.pagination import _advance as _advance
from ..agent_browser.pagination import _pagination as _pagination
from ..agent_browser.pagination import _standard_next_page as _standard_next_page

__all__ = ["AgentBrowser", "BrowserError", "PAGE_SNAPSHOT", "RestrictedPage"]
