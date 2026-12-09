"""Collect public notices from the 景德镇阳光采购平台 search page."""

import os
import re
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from threading import Event
from time import monotonic
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent
from .windows_uia import Element, ReadDocument, open_window


SOURCE = "景德镇阳光采购平台"
ORIGIN = "https://www.jdzygcg.com"
SEARCH = f"{ORIGIN}/notice/search"
QUERY = "公告搜索"
PUBLISHED = re.compile(r"发布日期\s*[:：]\s*(.*)")
RESULT_COUNT = re.compile(r"(\d[\d,]*)\s*个相关结果")
DETAIL_PATH = re.compile(r"/notice/\d+/?")
DESCENDING = frozenset(("发布日期倒序", "发布时间倒序", "发布日期从新到旧", "发布时间从新到旧"))
CATEGORIES = {
    "采购": "采购公告",
    "变更": "变更公告",
    "结果": "结果公示",
}
WAIT_SECONDS = 120

OpenSearch = Callable[[str], AbstractContextManager[ReadDocument]]


@dataclass(frozen=True)
class SearchPage:
    cards: tuple[Element, ...]
    total: int | None
    newest_first: bool
    last: bool
    next_button: Element | None


def source(
    start: date, end: date, max_pages: int, *,
    stop: Event | None = None, report: Callable[[str], None] = print, open_search: OpenSearch | None = None,
) -> CollectionSource:
    stop = stop if stop is not None else Event()
    return CollectionSource(SOURCE, partial(
        _read_notices, start, end, max_pages, stop, report, open_search or partial(open_window, stop=stop),
    ))


def _search_url(number: int, recent: bool) -> str:
    params = {"page": number}
    if recent:
        params["releaseTime"] = 30
    return f"{SEARCH}?{urlencode(params)}"


def _matches_url(actual: str, expected: str) -> bool:
    try:
        current, target = urlsplit(urljoin(SEARCH, actual)), urlsplit(expected)
    except ValueError:
        return False
    return bool(actual) and (current.scheme, current.netloc, current.path, parse_qs(current.query)) == (
        target.scheme, target.netloc, target.path, parse_qs(target.query),
    )


def _detail_link(href: str) -> str:
    try:
        link = urlsplit(urljoin(SEARCH, href))
    except ValueError:
        return ""
    if f"{link.scheme}://{link.netloc}" != ORIGIN or not DETAIL_PATH.fullmatch(link.path):
        return ""
    return link._replace(fragment="", path=link.path.rstrip("/")).geturl()


def _title_link(card: Element) -> Element | None:
    return next((node for node in card.children if node.has_class("content-type")), None)


def _notice(card: Element, number: int) -> Notice:
    anchor = _title_link(card)
    location = f"第 {number} 条公告"
    if anchor is None or not anchor.name:
        raise SiteError(f"{location}缺少标题")
    title = anchor.name
    if not (link := _detail_link(anchor.value)):
        raise SiteError(f"{location}缺少有效详情链接（{title}）")

    tags = [node for node in card.walk() if node.has_class("project-tag")]
    # The first badge is the procurement method, followed by the notice type.
    label = (_text(tags[1]) if len(tags) > 1 else "").strip()
    if not label:
        raise SiteError(f"{location}缺少公告类型（{title}）")

    for node in card.walk():
        if node.has_class("desc-item") and (published := PUBLISHED.fullmatch(_text(node).strip())):
            raw_date = published[1].strip()
            if not raw_date:
                break
            try:
                published_date = date.fromisoformat(raw_date)
            except ValueError as error:
                raise SiteError(f"{location}发布日期无效（{title}，{raw_date}）") from error
            return Notice(title, published_date, CATEGORIES.get(label, label), link)
    raise SiteError(f"{location}缺少发布日期（{title}）")


def _text(element: Element) -> str:
    return element.name or " ".join(filter(None, map(_text, element.children)))


def _wait_for_page(
    read: ReadDocument, number: int, recent: bool, seen_batches: set[frozenset[str]],
    stop: Event, report: Callable[[str], None],
) -> SearchPage | None:
    started = monotonic()
    prompted = False
    expected = _search_url(number, recent)
    while not stop.is_set():
        reason = "等待站点公告列表超时"
        if document := read():
            nodes = tuple(document.walk())
            names = {node.name for node in nodes}
            if document.name.strip() == "405" or any("HTTP ERROR 405" in name for name in names):
                reason = "站点返回 HTTP 405，访问被阻断"
            elif _matches_url(document.value, expected):
                cards = tuple(node for node in nodes if node.has_class("project-card"))
                counts = (match for name in names if (match := RESULT_COUNT.fullmatch(name)))
                count = next(counts, None)
                total = int(count[1].replace(",", "")) if count else None
                pager = next((node for node in nodes if node.has_class("pager-box")), None)
                controls = tuple(pager.walk()) if pager else ()
                active = next((node for node in controls if node.has_class("number") and node.has_class("active")), None)
                at_page = active is not None and active.name == str(number) if pager else number == 1
                if not at_page:
                    reason = f"等待目标页码 {number} 确认超时"
                elif cards or total == 0 or "无搜索结果" in names:
                    batch = frozenset(_detail_link(link.value) or link.name for card in cards if (link := _title_link(card)))
                    if batch in seen_batches:
                        reason = "翻页后重复返回同一批公告，等待新列表超时"
                    else:
                        seen_batches.add(batch)
                        button = next((node for node in controls if node.has_class("btn-next")), None)
                        last = (
                            button.has_class("disabled") if button else
                            pager is None and (not cards or total == len(cards))
                        )
                        newest_first = any(node.has_class("active") and node.name in DESCENDING for node in nodes)
                        return SearchPage(cards, total, newest_first, last, button)
            elif number > 1:
                reason = f"翻页后未到达目标页码 {number}"
        elapsed = monotonic() - started
        if elapsed >= WAIT_SECONDS:
            raise SiteError(f"{reason}（{expected}）")
        if not prompted and elapsed >= 3:
            report(f"{SOURCE} · 等待公告列表。请在采集窗口按站点提示操作，列表出现后会自动继续。")
            prompted = True
        stop.wait(0.5)
    return None


def _read_notices(
    start: date, end: date, max_pages: int, stop: Event,
    report: Callable[[str], None], open_search: OpenSearch,
) -> Generator[SourceEvent, None, None]:
    yield PageProgress(QUERY, 1, max_pages)
    today = date.today()
    recent = today - timedelta(days=29) <= start <= end <= today
    if recent and (reason := os.environ.get("PROCUREMENT_SUNSHINE_UNFILTERED")):
        report(f"{SOURCE} · 从未限定发布时间的第 1 页采集 · {reason}")
        recent = False
    seen_batches: set[frozenset[str]] = set()
    seen_links: set[str] = set()
    previous_date: date | None = None
    descending = True
    with open_search(_search_url(1, recent)) as read:
        for number in range(1, max_pages + 1):
            page = _wait_for_page(read, number, recent, seen_batches, stop, report)
            if page is None:
                return
            descending = descending and page.newest_first
            for position, card in enumerate(page.cards, 1):
                if stop.is_set():
                    return
                try:
                    notice = _notice(card, position)
                except SiteError as error:
                    descending = False
                    yield error
                    continue
                if previous_date is not None and notice.published > previous_date:
                    descending = False
                previous_date = notice.published
                if notice.link not in seen_links:
                    seen_links.add(notice.link)
                    yield notice
            yield PageProgress(QUERY, number, max_pages, finished=True)
            if stop.is_set():
                return
            if page.last:
                if page.total is None:
                    raise SiteError("已到末页，但无法读取页面显示的公告总数。")
                if len(seen_links) != page.total:
                    raise SiteError(f"已到末页，去重后有 {len(seen_links)} 条有效公告，页面显示共 {page.total} 条。")
                report(f"{SOURCE} · 已到末页 · 核对 {page.total} 条公告")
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
            button = page.next_button
            if button is None or button.invoke is None or not _matches_url(button.value, _search_url(number + 1, recent)):
                raise SiteError("找不到可打开目标页码的「下一页」控件。")
            button.invoke()
