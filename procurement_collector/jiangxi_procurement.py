"""Collect the Jiangxi government procurement search results in visible Chrome."""

import re
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from datetime import date
from functools import partial
from threading import Event
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit

from .sources import CollectionSource, MatchesTitle, Notice, PageProgress, SiteError, SourceEvent
from .sunshine_uia import ReaderReply, ReaderRow, Request, open_reader


SOURCE = "江西省政府采购网"
ENTRY = "https://zfcg.jxf.gov.cn/maincms-web/fullSearchingJx"
REGION = "景德镇市"
WAIT_SECONDS = 120
OpenSearch = Callable[[str], AbstractContextManager[Request]]


def source(
    start: date, end: date, max_pages: int, *,
    stop: Event | None = None, report: Callable[[str], None] = print, open_search: OpenSearch | None = None,
) -> CollectionSource:
    stop = stop if stop is not None else Event()
    reader = partial(_read_notices, start, end, max_pages, stop, report, open_search or partial(open_reader, stop=stop))
    return CollectionSource(SOURCE, partial(reader, lambda _title: True), reader)


def _detail_link(value: str) -> str:
    try:
        address = urlsplit(urljoin(ENTRY, value))
        identifiers = parse_qs(address.query).get("id", [])
    except ValueError:
        return ""
    if (address.scheme == "https" and address.netloc.lower() == "zfcg.jxf.gov.cn"
            and address.path == "/maincms-web/articleJx" and len(identifiers) == 1
            and re.fullmatch(r"[0-9a-fA-F-]+", identifiers[0])):
        return address.geturl()
    return ""


def _wait(
    request: Request, command: str, ready: Callable[[ReaderReply], bool], task: str,
    stop: Event, report: Callable[[str], None],
) -> ReaderReply | None:
    started = monotonic()
    prompted = False
    while not stop.is_set():
        reply = request(command)
        if stop.is_set():
            return None
        if ready(reply):
            return reply
        reason = reply.get("waiting", "站点尚未返回结果")
        elapsed = monotonic() - started
        if elapsed >= WAIT_SECONDS:
            raise SiteError(f"{task}超时 · {reason}")
        if elapsed >= 3 and not prompted:
            report(f"{SOURCE} · {task} · {reason}。请在采集窗口按站点提示操作，确认后将自动继续。")
            prompted = True
        stop.wait(0.5)
    return None


def _notice(
    row: ReaderRow, start: date, end: date, matches_title: MatchesTitle,
) -> Notice | None:
    title = row["title"].strip()
    if title and not matches_title(title):
        return None
    if row["error"]:
        raise SiteError(row["error"])
    if not title:
        raise SiteError("缺少公告标题。")
    try:
        published = date.fromisoformat(row["day"])
    except ValueError as error:
        raise SiteError("缺少有效发布日期。") from error
    if not start <= published <= end:
        return None
    category = row["category"].strip()
    if category in ("采购意向公告", "政府采购意向公告"):
        category = "采购意向"
    if not category and "政府采购意向公告" in title:
        category = "采购意向"
    if not category:
        raise SiteError("无法确认公告类型。")
    return Notice(title, published, category, _detail_link(row["url"]))


def _read_detail(
    request: Request, position: int, stop: Event, report: Callable[[str], None],
) -> str:
    try:
        _wait_for_action(request, f"open {position}", "等待打开公告详情", stop, report)
        reply = _wait(request, "detail", lambda reply: "url" in reply, "等待读取详情链接", stop, report)
    finally:
        if not stop.is_set():
            _wait_for_action(request, "return", "等待返回公告列表", stop, report)
    return _detail_link(reply.get("url", "")) if reply is not None else ""


def _wait_for_action(request: Request, command: str, task: str, stop: Event, report: Callable[[str], None]) -> None:
    _wait(request, command, lambda reply: "waiting" not in reply, task, stop, report)


def _read_notices(
    start: date, end: date, max_pages: int, stop: Event, report: Callable[[str], None],
    open_search: OpenSearch, matches_title: MatchesTitle,
) -> Generator[SourceEvent, None, None]:
    yield PageProgress(REGION, 1, max_pages)
    if stop.is_set():
        return
    seen_batches: set[tuple[str, ...]] = set()
    with open_search(ENTRY) as request:
        _wait_for_action(request, f"search {start.isoformat()} {end.isoformat()}", "等待设置查询", stop, report)
        for number in range(1, max_pages + 1):
            page = _wait(request, f"read {number}", lambda reply: "rows" in reply,
                         f"等待景德镇市公告第 {number} 页", stop, report)
            if page is None:
                return
            batch = tuple(row["identity"] for row in page["rows"])
            if batch in seen_batches:
                raise SiteError("翻页后重复返回同一批公告。")
            seen_batches.add(batch)
            for position, row in enumerate(page["rows"], 1):
                if stop.is_set():
                    return
                try:
                    notice = _notice(row, start, end, matches_title)
                    if notice is None:
                        continue
                    if not notice.link:
                        link = _read_detail(request, position, stop, report)
                        if not link:
                            raise SiteError("无法取得有效详情链接。")
                        notice = Notice(notice.title, notice.published, notice.category, link)
                except SiteError as error:
                    yield SiteError(f"第 {position} 条公告（{row['title']}） · {error}")
                    continue
                yield notice
            if stop.is_set():
                return
            yield PageProgress(REGION, number, max_pages, finished=True)
            if page.get("last") or number == max_pages:
                return
            yield PageProgress(REGION, number + 1, max_pages)
            _wait_for_action(request, f"next {number + 1}", "等待打开下一页", stop, report)
