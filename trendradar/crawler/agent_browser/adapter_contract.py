"""Records and page evidence supplied by a URL-specific website adapter."""

from dataclasses import dataclass
from typing import Protocol

from trendradar.core.publication_window import PublicationWindow

from .adapter_session import AdapterSession


@dataclass(frozen=True)
class ListingRecord:
    url: str
    title: str
    published: str = ""
    pinned: bool = False


@dataclass(frozen=True)
class ListingPage:
    """A browser observation with the URL and row order seen by the adapter.

    Use a next-page token for a known action. Set terminal or ordering flags
    when the page supplies that evidence. An empty first list requires its own
    confirmation, since a dynamically loading list can also have zero rows.
    """

    url: str
    records: tuple[ListingRecord, ...] = ()
    next_page: str | None = None
    scoped: bool = True
    publication_descending: bool = False
    end_confirmed: bool = False
    empty_confirmed: bool = False


class WebsiteAdapter(Protocol):
    """Return page facts while the collector controls traversal and coverage."""

    def open(self, session: AdapterSession, window: PublicationWindow | None) -> None: ...

    def read(self, session: AdapterSession) -> ListingPage: ...

    def advance(self, session: AdapterSession, next_page: str) -> None: ...
