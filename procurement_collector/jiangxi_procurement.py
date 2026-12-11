"""Collect the Jiangxi government procurement search results in visible Chrome."""

import re
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from dataclasses import replace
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


def is_intent_title(title: str) -> bool:
    return "采购意向" in title


def source(
    start: date, end: date, max_pages: int, *,
    start_page: int = 1,
    stop: Event | None = None, report: Callable[[str], None] = print, open_search: OpenSearch | None = None,
) -> CollectionSource:
    """Read project names for intents and resolve links for matching list titles."""
    stop = stop if stop is not None else Event()
    if start_page < 1:
        raise ValueError("起始页必须是正整数")
    reader = partial(_read_notices, start, end, start_page, max_pages, stop, report,
                     open_search or partial(open_reader, stop=stop))
    return CollectionSource(SOURCE, partial(reader, None), reader)


def _detail_link(value: str) -> str:
    try:
        address = urlsplit(urljoin(ENTRY, value))
        identifiers = parse_qs(address.query, keep_blank_values=True).get("id", [])
        valid_origin = (address.scheme == "https" and address.hostname == "zfcg.jxf.gov.cn"
                        and address.port in (None, 443) and address.username is None)
    except ValueError:
        return ""
    if (valid_origin and address.path == "/maincms-web/articleJx" and len(identifiers) == 1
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
    row: ReaderRow, start: date, end: date, matches_title: MatchesTitle | None,
) -> Notice | None:
    title = row["title"].strip()
    if title and matches_title is not None and not matches_title(title):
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
    warnings = () if category else ("无法确认公告类型。",)
    return Notice(title, published, category, _detail_link(row["url"]), export_warnings=warnings)


def _read_detail(
    request: Request, position: int, notice: Notice, intent: bool, stop: Event, report: Callable[[str], None],
) -> Notice | None:
    _wait_for_action(request, f"open {position}", "等待打开公告详情", stop, report)
    if intent:
        reply = _wait(request, "detail projects", lambda reply: "projects" in reply, "等待读取采购项目名称", stop, report)
    else:
        reply = _wait(request, "detail", lambda reply: "url" in reply, "等待读取详情链接", stop, report)
    if reply is None:
        return None
    projects = tuple(name.strip() for name in reply.get("projects", []) if name.strip())
    if intent and not projects:
        raise SiteError("详情中未读到采购项目名称。")
    link = notice.link or _detail_link(reply.get("url", ""))
    warnings = notice.export_warnings
    if not link:
        warnings += ("详情页未提供有效详情链接。",)
    return replace(notice, link=link, project_names=projects, export_warnings=warnings)


def _wait_for_action(request: Request, command: str, task: str, stop: Event, report: Callable[[str], None]) -> None:
    _wait(request, command, lambda reply: "waiting" not in reply, task, stop, report)


def _read_notices(
    start: date, end: date, start_page: int, max_pages: int, stop: Event, report: Callable[[str], None],
    open_search: OpenSearch, matches_title: MatchesTitle | None,
) -> Generator[SourceEvent, None, None]:
    yield PageProgress(REGION, start_page, max_pages)
    if stop.is_set():
        return
    seen_batches: set[tuple[str, ...]] = set()
    with open_search(ENTRY) as request:
        _wait_for_action(request, f"search {start.isoformat()} {end.isoformat()}", "等待设置查询", stop, report)
        if start_page > 1:
            first = _wait(request, "read 1", lambda reply: "rows" in reply, "等待查询结果刷新", stop, report)
            if first is None:
                return
            if first.get("last"):
                raise SiteError(f"查询结果没有第 {start_page} 页。")
            seen_batches.add(tuple(row["identity"] for row in first["rows"]))
            _wait_for_action(request, f"jump {start_page}", f"等待跳转到第 {start_page} 页", stop, report)
        final_page = start_page + max_pages - 1
        for number in range(start_page, final_page + 1):
            page = _wait(request, f"read {number}", lambda reply: "rows" in reply,
                         f"等待景德镇市公告第 {number} 页", stop, report)
            if page is None:
                return
            batch = tuple(row["identity"] for row in page["rows"])
            if batch in seen_batches:
                raise SiteError("翻页后重复返回同一批公告。")
            seen_batches.add(batch)
            list_available = True
            for position, row in enumerate(page["rows"], 1):
                if stop.is_set():
                    return
                location = f"第 {position} 条公告（{row['title']}）"
                intent = is_intent_title(row["title"])
                try:
                    notice = _notice(row, start, end, None if intent else matches_title)
                except SiteError as error:
                    yield SiteError(f"{location} · {error}")
                    continue
                if notice is None:
                    continue
                if not intent and notice.link:
                    yield notice
                    continue
                if not intent and matches_title is None:
                    yield SiteError(f"{location} · 列表缺少详情链接。")
                    continue
                try:
                    if not list_available:
                        raise SiteError("无法返回列表以打开详情。")
                    detail = _read_detail(request, position, notice, intent, stop, report)
                    if detail is None:
                        return
                    yield detail
                except SiteError as error:
                    if intent:
                        yield SiteError(f"{location} · {error}")
                    else:
                        warning = f"无法取得详情链接（{error}）"
                        yield replace(notice, export_warnings=(*notice.export_warnings, warning))
                if list_available:
                    try:
                        _wait_for_action(request, "return", "等待返回公告列表", stop, report)
                    except SiteError as error:
                        yield SiteError(f"{location} · {error}")
                        list_available = False
            if stop.is_set() or not list_available:
                return
            yield PageProgress(REGION, number, max_pages, finished=True)
            if page.get("last") or number == final_page:
                return
            yield PageProgress(REGION, number + 1, max_pages)
            _wait_for_action(request, f"next {number + 1}", "等待打开下一页", stop, report)
