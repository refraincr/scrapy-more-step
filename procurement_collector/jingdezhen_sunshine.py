"""Collect Jingdezhen Sunshine notices through the visible Chrome search page."""

import os
import re
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from datetime import date, timedelta
from functools import partial
from threading import Event
from time import monotonic
from urllib.parse import urljoin, urlsplit

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent
from .sunshine_uia import ReaderReply, ReaderRow, Request, open_reader


SOURCE = "景德镇阳光采购平台"
ORIGIN = "https://www.jdzygcg.com"
SEARCH = f"{ORIGIN}/notice/search"
QUERY = "公告搜索"
DETAIL_PATH = re.compile(r"/notice/\d+/?")
DETAIL_HOSTS = frozenset(("www.jdzygcg.com", "jdzygcg.com"))
CATEGORIES = {"采购": "采购公告", "变更": "变更公告", "结果": "结果公示"}
WAIT_SECONDS = 120

OpenSearch = Callable[[str], AbstractContextManager[Request]]


def source(
    start: date, end: date, max_pages: int, *,
    stop: Event | None = None, report: Callable[[str], None] = print, open_search: OpenSearch | None = None,
) -> CollectionSource:
    stop = stop if stop is not None else Event()
    return CollectionSource(SOURCE, partial(
        _read_notices, start, end, max_pages, stop, report, open_search or partial(open_reader, stop=stop),
    ))


def _notice(row: ReaderRow, position: int) -> Notice:
    title = row["title"].strip()
    location = f"第 {position} 条公告" + (f"（{title}）" if title else "")
    if row["error"]:
        raise SiteError(f"{location} · {row['error']}")
    if not title:
        raise SiteError(f"{location}缺少标题。")
    try:
        link = urlsplit(urljoin(SEARCH, row["url"]))
    except ValueError as error:
        raise SiteError(f"{location}缺少有效详情链接。") from error
    if link.scheme != "https" or link.netloc.lower() not in DETAIL_HOSTS or not DETAIL_PATH.fullmatch(link.path):
        raise SiteError(f"{location}缺少有效详情链接。")
    label = row["category"].strip()
    if not label:
        raise SiteError(f"{location}缺少公告类型。")
    if not row["day"]:
        raise SiteError(f"{location}缺少发布日期。")
    try:
        published = date.fromisoformat(row["day"])
    except ValueError as error:
        raise SiteError(f"{location}的发布日期无效（{row['day']}）。") from error
    return Notice(title, published, CATEGORIES.get(label, label), link.geturl())


def _wait_for_page(
    request: Request, number: int, seen_batches: set[frozenset[str]], stop: Event, report: Callable[[str], None],
) -> ReaderReply | None:
    started = monotonic()
    prompted = False
    while not stop.is_set():
        reply = request(f"read {number}")
        if stop.is_set():
            return None
        rows = reply.get("rows")
        if rows is not None:
            batch = frozenset(row["identity"] for row in rows)
            if batch not in seen_batches:
                seen_batches.add(batch)
                return reply
            reason = "翻页后重复返回同一批公告"
        else:
            reason = reply.get("waiting", "公告列表尚未加载")
        elapsed = monotonic() - started
        if elapsed >= WAIT_SECONDS:
            raise SiteError(f"等待第 {number} 页超时 · {reason}")
        if not prompted and elapsed >= 3:
            report(f"{SOURCE} · 等待公告列表 · {reason}。请在采集窗口按站点提示操作，列表出现后会自动继续。")
            prompted = True
        stop.wait(0.5)
    return None


def _read_notices(
    start: date, end: date, max_pages: int, stop: Event, report: Callable[[str], None], open_search: OpenSearch,
) -> Generator[SourceEvent, None, None]:
    yield PageProgress(QUERY, 1, max_pages)
    if stop.is_set():
        return
    today = date.today()
    recent = today - timedelta(days=29) <= start <= end <= today
    if recent and (reason := os.environ.get("PROCUREMENT_SUNSHINE_UNFILTERED", "").strip()):
        report(f"{SOURCE} · 从未限定发布时间的第 1 页重新采集 · {reason}")
        recent = False
    url = f"{SEARCH}?page=1" + ("&releaseTime=30" if recent else "")
    seen_batches: set[frozenset[str]] = set()
    seen_links: set[str] = set()
    previous_date: date | None = None
    descending = True
    with open_search(url) as request:
        for number in range(1, max_pages + 1):
            page = _wait_for_page(request, number, seen_batches, stop, report)
            if page is None:
                return
            descending = descending and page.get("descending", False)
            for position, row in enumerate(page["rows"], 1):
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
                identity = urlsplit(notice.link).path.rstrip("/")
                if identity not in seen_links:
                    seen_links.add(identity)
                    yield notice
            if stop.is_set():
                return
            yield PageProgress(QUERY, number, max_pages, finished=True)
            if page.get("last"):
                total = page.get("total")
                if total is None:
                    raise SiteError("已到末页，但无法读取页面显示的公告总数。")
                if len(seen_links) != total:
                    raise SiteError(f"已到末页，去重后有 {len(seen_links)} 条有效公告，页面显示共 {total} 条。")
                report(f"{SOURCE} · 已到末页 · 核对 {total} 条公告")
                return
            if descending and previous_date is not None and previous_date < start:
                report(f"{SOURCE} · 已越过开始日期 {start.isoformat()}")
                return
            if number == max_pages:
                report(f"{SOURCE} · 达到页数上限（{max_pages} 页）")
                return
            yield PageProgress(QUERY, number + 1, max_pages)
            if stop.is_set():
                return
            request(f"next {number + 1}")
