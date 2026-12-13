"""Read the public 中国政府采购网 full-text search results."""

import re
from collections.abc import Callable, Generator
from datetime import date
from http.client import HTTPException
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request

from bs4 import BeautifulSoup, Tag
from playwright import sync_api

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent
from .sunshine_uia import browser_executable


SOURCE = "中国政府采购网"
SEARCH_URL = "https://search.ccgp.gov.cn/bxsearch"
FULL_TEXT_QUERY = "景德镇"
PAGE_SIZE = 20
BROWSER_TIMEOUT_MS = 20_000
RESULT_COUNT = re.compile(r"共\s*找到\s*(\d+)\s*条")
PUBLISHED_DATE = re.compile(r"^([0-9]{4}[.\-][0-9]{2}[.\-][0-9]{2})(?=\s|\||$)")
FetchSearchPage = Callable[[Request], str]


def source(start: date, end: date, max_pages: int, *, fetch: FetchSearchPage | None = None) -> CollectionSource:
    if fetch is None:
        return CollectionSource(SOURCE, lambda: _read_with_chrome(start, end, max_pages))
    return CollectionSource(SOURCE, lambda: _read_notices(start, end, max_pages, fetch))


def _read_with_chrome(start: date, end: date, max_pages: int) -> Generator[SourceEvent, None, None]:
    chrome = browser_executable().resolve()
    if not chrome.is_file():
        raise SiteError(f"找不到 Chrome for Testing（{chrome}）。请核对程序目录下的 browser 目录。")

    try:
        with sync_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=chrome, headless=False, timeout=BROWSER_TIMEOUT_MS,
            )
            try:
                page = browser.new_page()

                def fetch(request: Request) -> str:
                    response = page.goto(
                        request.full_url, wait_until="domcontentloaded", timeout=BROWSER_TIMEOUT_MS,
                    )
                    if response is None:
                        raise SiteError("浏览器未收到采购公告搜索页响应")
                    if not response.ok:
                        raise SiteError(f"无法读取采购公告搜索结果（HTTP {response.status}）")
                    return page.content()

                yield from _read_notices(start, end, max_pages, fetch)
            finally:
                browser.close()
    except sync_api.Error as error:
        reason = str(error).partition("\n")[0] or type(error).__name__
        raise SiteError(f"Chrome for Testing 采集失败（{reason}）") from error


def _read_notices(start: date, end: date, max_pages: int, fetch: FetchSearchPage) -> Generator[SourceEvent, None, None]:
    query = f"{FULL_TEXT_QUERY}（全文）"
    for page in range(1, max_pages + 1):
        yield PageProgress(query, page, max_pages)
        entries, total = _load_page(start, end, page, fetch)
        for entry in entries:
            try:
                yield _parse_notice(entry)
            except SiteError as error:
                yield error
        yield PageProgress(query, page, max_pages, finished=True)
        if not entries or (total is not None and page * PAGE_SIZE >= total):
            break


def _load_page(start: date, end: date, page: int, fetch: FetchSearchPage) -> tuple[list[Tag], int | None]:
    params = urlencode({
        "searchtype": 2, "page_index": page, "bidSort": 0, "buyerName": "", "projectId": "",
        "pinMu": 0, "bidType": 0, "dbselect": "bidx", "kw": FULL_TEXT_QUERY,
        "start_time": start.isoformat().replace("-", ":"), "end_time": end.isoformat().replace("-", ":"),
        "timeType": 6, "displayZone": "", "zoneId": "", "pppStatus": 0, "agentName": "",
    })
    request = Request(f"{SEARCH_URL}?{params}", headers={"Accept": "text/html"})
    try:
        html = fetch(request)
    except (OSError, HTTPException, UnicodeError) as error:
        raise SiteError(f"无法读取采购公告搜索结果（{error}）") from error
    soup = BeautifulSoup(html, "html.parser")
    if soup.title is not None and "频繁访问" in soup.title.get_text(strip=True):
        raise SiteError("站点提示访问过于频繁，请稍后重试")
    count = RESULT_COUNT.search(soup.get_text(" ", strip=True))
    total = int(count[1]) if count is not None else None
    listing = soup.select_one(".vT-srch-result-list-bid")
    if listing is None:
        if total == 0:
            return [], total
        raise SiteError("无法识别采购公告搜索结果页")
    entries = list(listing.select(":scope > li"))
    if not entries and total is not None and (page - 1) * PAGE_SIZE < total:
        raise SiteError("搜索页报告有公告，但结果列表为空")
    return entries, total


def _parse_notice(entry: Tag) -> Notice:
    anchor = entry.select_one(":scope > a[href]")
    if anchor is None:
        raise SiteError("采购公告缺少标题或详情链接")
    title = anchor.get_text().strip()
    href = anchor.get("href")
    if not title or not isinstance(href, str) or not href.strip():
        raise SiteError("采购公告缺少标题或详情链接")
    try:
        link = urljoin(SEARCH_URL, href.strip())
        destination = urlsplit(link)
    except ValueError as error:
        raise SiteError(f"采购公告详情链接无效（{title}）") from error
    if destination.scheme not in {"http", "https"} or not destination.hostname:
        raise SiteError(f"采购公告详情链接无效（{title}）")

    metadata = entry.select_one(":scope > span")
    published = PUBLISHED_DATE.match(metadata.get_text(strip=True)) if metadata is not None else None
    if published is None:
        raise SiteError(f"采购公告缺少发布日期（{title}）")
    try:
        day = date.fromisoformat(published[1].replace(".", "-"))
    except ValueError as error:
        raise SiteError(f"采购公告发布日期无效（{title}）") from error

    category_tag = metadata.select_one(":scope > br + strong") if metadata is not None else None
    category = category_tag.get_text(strip=True) if category_tag is not None else ""
    if not category:
        raise SiteError(f"采购公告缺少公告类型（{title}）")
    return Notice(title, day, category, link)
