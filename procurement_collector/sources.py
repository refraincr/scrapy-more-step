"""Shared collection source contracts and HTTP request handling."""

from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import date
from urllib.request import Request, urlopen


class SiteError(Exception):
    """The source did not return the expected notice or search page."""


@dataclass(frozen=True)
class Notice:
    title: str
    published: date
    category: str
    link: str
    project_names: tuple[str, ...] = ()
    export_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PageProgress:
    query: str
    number: int
    max_pages: int
    finished: bool = False


SourceEvent = Notice | PageProgress | SiteError
MatchesTitle = Callable[[str], bool]


@dataclass(frozen=True)
class CollectionSource:
    """Report pages and notices, optionally screening titles before opening details."""

    name: str
    read: Callable[[], Generator[SourceEvent, None, None]]
    read_matching: Callable[[MatchesTitle], Generator[SourceEvent, None, None]] | None = None


def fetch_text(request: Request, *, validate_url: Callable[[str], None] | None = None) -> str:
    with urlopen(request, timeout=15) as response:
        if validate_url is not None:
            validate_url(response.geturl())
        body: bytes = response.read()
        return body.decode(response.headers.get_content_charset() or "utf-8")
