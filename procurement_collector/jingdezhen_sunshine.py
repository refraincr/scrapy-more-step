"""Collect public notices from the 景德镇阳光采购平台 search page."""

import re
from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date
from functools import partial
from threading import Event
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag
from playwright.sync_api import Error, Page, TimeoutError, sync_playwright

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent


SOURCE = "景德镇阳光采购平台"
ORIGIN = "https://www.jdzygcg.com"
SEARCH = f"{ORIGIN}/notice/search"
QUERY = "公告搜索"
PUBLISHED = re.compile(r"发布日期\s*[:：]\s*(\d{4}-\d{2}-\d{2})")
RESULT_COUNT = re.compile(r"(\d[\d,]*)\s*个相关结果")
EMPTY_RESULTS = "无搜索结果"
ZERO_RESULTS = re.compile(r"^\s*0\s*个相关结果\s*$")
DETAIL_PATH = re.compile(r"/notice/\d+/?")
METADATA_LABEL = re.compile(r"(?:地区|代理机构|采购单位|发布日期|剩余时间)\s*[:：]")
CATEGORIES = {
    "采购": "采购公告", "采购公告": "采购公告",
    "变更": "变更公告", "变更公告": "变更公告",
    "结果": "结果公示", "结果公示": "结果公示",
}

LoadSearchPage = Callable[[str], str]
OpenSearch = Callable[[], AbstractContextManager[LoadSearchPage]]


def source(
    start: date, _end: date, max_pages: int, *,
    stop: Event | None = None, report: Callable[[str], None] = print, open_search: OpenSearch | None = None,
) -> CollectionSource:
    stop = stop if stop is not None else Event()
    open_search = open_search or partial(_open_browser, report, stop)
    return CollectionSource(SOURCE, partial(_read_notices, start, max_pages, stop, open_search))


@contextmanager
def _open_browser(report: Callable[[str], None], stop: Event) -> Iterator[LoadSearchPage]:
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="msedge", headless=False)
        except Error as error:
            raise SiteError("无法打开可见的 Microsoft Edge 浏览器，请检查 Edge 是否已安装。") from error
        try:
            yield partial(_load_page, browser.new_page(), report, stop)
        finally:
            browser.close()


def _load_page(page: Page, report: Callable[[str], None], stop: Event, url: str) -> str:
    try:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=15_000)
        except TimeoutError:
            pass  # A page that is still loading can become readable in the same tab.
        empty = page.get_by_text(EMPTY_RESULTS).or_(page.get_by_text(ZERO_RESULTS))
        ready = page.get_by_text(PUBLISHED).or_(empty).first
        try:
            ready.wait_for(timeout=3_000)
        except TimeoutError:
            report(f"{SOURCE} · 等待公告列表。请在浏览器中按站点提示操作，列表出现后会自动继续。")
        expected = urlsplit(url)
        expected_page = parse_qs(expected.query).get("page")
        deadline = monotonic() + 120
        while not stop.is_set():
            current = urlsplit(page.url)
            on_search_page = (current.scheme, current.netloc, current.path) == (
                expected.scheme, expected.netloc, expected.path,
            ) and parse_qs(current.query).get("page") == expected_page
            if on_search_page and ready.is_visible():
                return page.content()
            if monotonic() >= deadline:
                title = page.title().strip()
                reason = "站点返回 HTTP 405，访问被阻断" if title == "405" else "等待站点公告列表超时"
                raise SiteError(f"{reason}（{url}）")
            # Keep Playwright responsive to navigations while the operator uses the browser.
            page.wait_for_timeout(500)
    except Error as error:
        if page.is_closed():
            raise SiteError("公告列表尚未读完，浏览器已关闭。") from error
        raise SiteError(f"无法在浏览器中读取公告列表（{url}，{str(error).splitlines()[0]}）") from error
    return ""


def _read_notices(
    start: date, max_pages: int, stop: Event, open_search: OpenSearch,
) -> Generator[SourceEvent, None, None]:
    yield PageProgress(QUERY, 1, max_pages)
    previous_date: date | None = None
    descending = True
    seen_pages: set[frozenset[str]] = set()
    seen_links: set[str] = set()
    with open_search() as load:
        for number in range(1, max_pages + 1):
            if number > 1:
                yield PageProgress(QUERY, number, max_pages)
            html = load(f"{SEARCH}?page={number}")
            if stop.is_set():
                return
            soup = BeautifulSoup(html, "html.parser")
            links = [(tag, link) for tag in soup.select("a[href]") if (link := _detail_link(tag))]
            text = soup.get_text(" ", strip=True)
            count = RESULT_COUNT.search(text)
            total = int(count[1].replace(",", "")) if count else None
            if not links and EMPTY_RESULTS not in text and total != 0:
                raise SiteError("未能识别公告搜索结果中的详情链接。")
            page_links = frozenset(link for _, link in links)
            if page_links in seen_pages:
                raise SiteError("翻页后重复返回同一批公告。")
            seen_pages.add(page_links)
            seen_links.update(page_links)
            for anchor, link in links:
                try:
                    notice = _parse_notice(anchor, link)
                except SiteError as error:
                    descending = False
                    yield error
                    continue
                if previous_date is not None and notice.published > previous_date:
                    descending = False
                previous_date = notice.published
                yield notice
            yield PageProgress(QUERY, number, max_pages, finished=True)
            # The documented default search orders by newest first. Check the whole page
            # before stopping so an older row cannot hide a later row on that page.
            older_page = descending and previous_date is not None and previous_date < start
            if not links or (total is not None and len(seen_links) >= total) or older_page:
                break


def _detail_link(tag: Tag) -> str:
    href = tag.get("href")
    if not isinstance(href, str):
        return ""
    try:
        link = urlsplit(urljoin(SEARCH, href))
    except ValueError:
        return ""
    if f"{link.scheme}://{link.netloc}" != ORIGIN or not DETAIL_PATH.fullmatch(link.path):
        return ""
    return link._replace(fragment="").geturl()


def _parse_notice(anchor: Tag, link: str) -> Notice:
    anchor_lines = anchor.get_text("\n", strip=True)
    for card in (anchor, *anchor.parents):
        if not isinstance(card, Tag):
            break
        if any(other is not anchor and _detail_link(other) for other in card.select("a[href]")):
            break
        text = card.get_text("\n", strip=True)
        published = PUBLISHED.search(text)
        if published is None:
            continue
        header = METADATA_LABEL.split(text, maxsplit=1)[0].strip()
        if not header:
            break
        if header.endswith(f"\n{anchor_lines}"):
            badges = header.removesuffix(anchor_lines).splitlines()
            title = anchor.get_text().strip()
        else:
            *badges, title = header.splitlines()
        if not title or not badges:
            continue
        label = badges[-1]
        # Results show the procurement method first and the notice type after it.
        category = CATEGORIES.get(label, label)
        try:
            return Notice(title, date.fromisoformat(published[1]), category, link)
        except ValueError as error:
            raise SiteError(f"公告发布日期无效（{title}）") from error
    raise SiteError(f"公告缺少可识别的标题、类型或发布日期（{link}）")
