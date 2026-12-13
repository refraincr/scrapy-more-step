"""Collect notices from the rendered Jingdezhen Sunshine search listing."""

import os
import re
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from datetime import date, timedelta
from threading import Event
from time import monotonic
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from .log_messages import LogLevel, LogMessage
from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent
from .sunshine_browser import Listing, Row, open_search


SOURCE = "景德镇阳光采购平台"
SEARCH = "https://www.jdzygcg.com/notice/search"
QUERY = "公告搜索"
DETAIL_PATH = re.compile(r"/notice/\d+/?")
DETAIL_HOSTS = {"www.jdzygcg.com", "jdzygcg.com"}
CATEGORIES = {"采购": "采购公告", "变更": "变更公告", "结果": "结果公示"}
WAIT_SECONDS = 120


class SearchWindow(Protocol):
    def read(self) -> Listing | str: ...
    def advance(self, page: int) -> None: ...


OpenSearch = Callable[[str], AbstractContextManager[SearchWindow]]
Batch = frozenset[str | Row]


def source(
    start: date, end: date, max_pages: int, *, stop: Event | None = None, report: Callable[[str], None] = print,
    open_window: OpenSearch = open_search,
) -> CollectionSource:
    cancelled = Event() if stop is None else stop
    return CollectionSource(SOURCE, lambda: _read_notices(start, end, max_pages, cancelled, report, open_window))


def _entry(start: date, end: date, report: Callable[[str], None]) -> str:
    today = date.today()
    recent = today - timedelta(days=29) <= start <= end <= today
    reason = os.environ.get("PROCUREMENT_SUNSHINE_UNFILTERED", "").strip()
    if recent and reason:
        report(f"{SOURCE} · 从未限定发布时间的第 1 页采集 · {reason}")
    return f"{SEARCH}?page=1" + ("&releaseTime=30" if recent and not reason else "")


def _detail_link(value: str) -> str | None:
    try:
        address = urlsplit(urljoin(SEARCH, value))
    except ValueError:
        return None
    if address.scheme != "https" or address.netloc.lower() not in DETAIL_HOSTS or not DETAIL_PATH.fullmatch(address.path):
        return None
    return f"https://www.jdzygcg.com{address.path.rstrip('/')}"


def _notice(row: Row, position: int) -> Notice:
    title = row.title.strip()
    label = row.category.strip()
    location = f"第 {position} 条公告" + (f"（{title}）" if title else "")
    if not title:
        raise SiteError(f"{location}缺少标题。")
    if not label:
        raise SiteError(f"{location}缺少公告类型。")
    if not row.published:
        raise SiteError(f"{location}缺少发布日期。")
    try:
        published = date.fromisoformat(row.published)
    except ValueError as error:
        raise SiteError(f"{location}的发布日期无效（{row.published}）。") from error
    link = _detail_link(row.link)
    if link is None:
        raise SiteError(f"{location}缺少有效详情链接。")
    return Notice(title, published, CATEGORIES.get(label, label), link)


def _wait_for_listing(
    window: SearchWindow, number: int, previous_batches: set[Batch], stop: Event, report: Callable[[str], None],
) -> Listing | None:
    started = monotonic()
    prompted = False
    while not stop.is_set():
        candidate = window.read()
        if isinstance(candidate, str):
            reason = candidate
        elif candidate.page != number:
            reason = f"浏览器仍显示第 {candidate.page} 页"
        else:
            batch = frozenset(_detail_link(row.link) or row for row in candidate.rows)
            if batch not in previous_batches:
                previous_batches.add(batch)
                return candidate
            reason = "翻页后重复返回同一批公告"
        elapsed = monotonic() - started
        if elapsed >= WAIT_SECONDS:
            raise SiteError(f"等待第 {number} 页超时 · {reason}")
        if not prompted and elapsed >= 3:
            report(LogMessage(f"{SOURCE} · 等待公告列表 · {reason}。如页面要求操作，请按窗口内提示完成。",
                              LogLevel.WARNING))
            prompted = True
        stop.wait(0.25)
    return None


def _read_notices(
    start: date, end: date, max_pages: int, stop: Event, report: Callable[[str], None], open_window: OpenSearch,
) -> Generator[SourceEvent, None, None]:
    yield PageProgress(QUERY, 1, max_pages)
    if stop.is_set():
        return
    previous_batches: set[Batch] = set()
    links: set[str] = set()
    previous_date: date | None = None
    descending = True
    with open_window(_entry(start, end, report)) as window:
        for number in range(1, max_pages + 1):
            if number > 1:
                yield PageProgress(QUERY, number, max_pages)
                if stop.is_set():
                    return
                window.advance(number)
            listing = _wait_for_listing(window, number, previous_batches, stop, report)
            if listing is None:
                return
            descending = descending and listing.descending
            for position, row in enumerate(listing.rows, 1):
                if stop.is_set():
                    return
                try:
                    notice = _notice(row, position)
                except SiteError as error:
                    descending = False
                    yield error
                    continue
                if previous_date is not None and notice.published > previous_date:
                    descending = False
                previous_date = notice.published
                if notice.link not in links:
                    links.add(notice.link)
                    yield notice
            if stop.is_set():
                return
            yield PageProgress(QUERY, number, max_pages, finished=True)
            if listing.last:
                if listing.total is None:
                    raise SiteError("已到末页，但无法读取页面显示的公告总数。")
                if len(links) != listing.total:
                    raise SiteError(f"已到末页，去重后有 {len(links)} 条有效公告，页面显示共 {listing.total} 条。")
                report(f"{SOURCE} · 已到末页 · 核对 {listing.total} 条公告")
                return
            if descending and previous_date is not None and previous_date < start:
                report(f"{SOURCE} · 已越过开始日期 {start.isoformat()}")
                return
    report(f"{SOURCE} · 达到页数上限（{max_pages} 页）")
