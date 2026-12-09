"""Read the public 中国政府采购网 full-text search results."""

import re
from collections.abc import Callable, Generator
from datetime import date
from http.client import HTTPException
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request

from bs4 import BeautifulSoup, Tag

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent, fetch_text


SOURCE = "中国政府采购网"
SEARCH_URL = "https://search.ccgp.gov.cn/bxsearch"
FULL_TEXT_QUERY = "景德镇"
PAGE_SIZE = 20
RESULT_COUNT = re.compile(r"共\s*找到\s*(\d+)\s*条")
PUBLISHED_DATE = re.compile(r"^([0-9]{4}[.\-][0-9]{2}[.\-][0-9]{2})(?=\s|\||$)")
FetchSearchPage = Callable[[Request], str]


def source(start: date, end: date, max_pages: int, *, fetch: FetchSearchPage = fetch_text) -> CollectionSource:
    return CollectionSource(SOURCE, lambda: _read_notices(start, end, max_pages, fetch))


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
