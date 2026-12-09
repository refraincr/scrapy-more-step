"""Notices and page progress reported by a collection source."""

from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import date


class SiteError(Exception):
    """The source did not return the expected notice or search page."""


@dataclass(frozen=True)
class Notice:
    title: str
    published: date
    category: str
    link: str


@dataclass(frozen=True)
class PageProgress:
    query: str
    number: int
    max_pages: int
    finished: bool = False


SourceEvent = Notice | PageProgress | SiteError


@dataclass(frozen=True)
class CollectionSource:
    """Report each page before reading it and again after reading its notices."""

    name: str
    read: Callable[[], Generator[SourceEvent, None, None]]
