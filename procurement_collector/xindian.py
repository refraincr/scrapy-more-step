"""Read the public 新点电子交易平台 full-text search results."""

import json
from collections.abc import Callable, Generator
from datetime import date, datetime
from http.client import HTTPException
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent

SOURCE = "新点电子交易平台"
QUERY = "景德镇"
ORIGIN = "https://www.etrading.cn"
SEARCH_URL = f"{ORIGIN}/search/fullsearch.html?wd={quote(QUERY)}&cate="
RESULTS_URL = f"{ORIGIN}/inteligentsearch_wz/rest/esinteligentsearch/getFullTextDataNew"
PAGE_SIZE = 10
SEARCH_RESULT_LIMIT = 500  # The full-text search page caps its pager at this count.

# Column names from https://www.etrading.cn/jyxx/notice_jyxx.html.
CATEGORIES = {
    "002001001": "招标公告", "002001002": "澄清/变更公告",
    "002001003": "中标候选人公示", "002001004": "中标/流标公示",
    "002002001": "招标公告", "002002002": "澄清/变更公告",
    "002002003": "中标候选人公示", "002002005": "中标/流标公示",
    "002003001": "招标公告", "002003002": "澄清/变更公告",
    "002003003": "中标候选人公示", "002003004": "中标/流标公示",
    "002004001": "招标公告", "002004004": "成交公示",
    "002008001": "招标公告", "002008002": "澄清/变更公告",
    "002008003": "中标候选人公示", "002008004": "中标/流标公示",
}

SendSearchRequest = Callable[[Request], str]


def _send(request: Request) -> str:
    with urlopen(request, timeout=15) as response:
        body: bytes = response.read()
        return body.decode(response.headers.get_content_charset() or "utf-8")


def source(start: date, max_pages: int, *, send: SendSearchRequest = _send) -> CollectionSource:
    return CollectionSource(SOURCE, lambda: _read_notices(start, max_pages, send))


def _read_notices(start: date, max_pages: int, send: SendSearchRequest) -> Generator[SourceEvent, None, None]:
    previous: date | None = None
    descending = True
    for page_number in range(1, max_pages + 1):
        yield PageProgress(QUERY, page_number, max_pages)
        offset = (page_number - 1) * PAGE_SIZE
        records, total = _load_page(offset, send)
        for record in records:
            try:
                notice = _parse_notice(record)
            except SiteError as error:
                descending = False
                yield error
                continue
            if previous is not None and notice.published > previous:
                descending = False
            previous = notice.published
            yield notice
        yield PageProgress(QUERY, page_number, max_pages, finished=True)

        if descending and previous is not None and previous < start:
            break
        if offset + PAGE_SIZE >= min(total, SEARCH_RESULT_LIMIT):
            break


def _load_page(offset: int, send: SendSearchRequest) -> tuple[list[object], int]:
    # Match the default query and pagination sent by the public search page.
    payload = {
        "token": "", "pn": offset, "rn": PAGE_SIZE,
        "wd": quote(QUERY), "inc_wd": "", "exc_wd": "", "fields": "title;content",
        "cnum": "002", "condition": [], "sdt": "", "edt": "", "sort": '{"webdate":0}', "ssort": "title",
        "cl": 500, "terminal": "", "time": None, "highlights": "title;content", "statistics": None,
        "unionCondition": None, "accuracy": "", "noParticiple": "", "searchRange": None,
    }
    request = Request(RESULTS_URL, data=json.dumps(payload).encode(), headers={
        "Referer": SEARCH_URL,
        "Origin": ORIGIN,
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Accept": "application/json, text/javascript, */*; q=0.01",
    })
    try:
        body = send(request)
    except (OSError, HTTPException, UnicodeError) as error:
        raise SiteError(f"无法读取新点全文搜索结果（{error}）") from error
    try:
        response = json.loads(body)
        if response["code"] != 200:
            raise SiteError(f"新点全文搜索返回错误（状态 {response['code']}）")
        result = json.loads(response["content"])["result"]
        total = result["totalcount"]
        records = result.get("records")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise SiteError("无法解析新点全文搜索结果") from error
    if type(total) is not int or total < 0:
        raise SiteError("新点全文搜索结果总数无效")
    if records is None and total <= offset:
        return [], total
    if not isinstance(records, list) or (not records and total > offset):
        raise SiteError("新点全文搜索结果缺少公告列表")
    return records, total


def _parse_notice(record: object) -> Notice:
    if not isinstance(record, dict):
        raise SiteError("新点全文搜索返回了无效的公告记录")
    title_html = record.get("title")
    webdate = record.get("webdate")
    link_url = record.get("linkurl")
    if not isinstance(title_html, str) or not isinstance(webdate, str) or not isinstance(link_url, str):
        raise SiteError("新点全文搜索结果缺少公告标题、发布时间或详情链接")
    title = BeautifulSoup(title_html, "html.parser").get_text().strip()
    if not title or not link_url.strip():
        raise SiteError("新点全文搜索结果的公告标题或详情链接为空")
    try:
        published = datetime.fromisoformat(webdate.strip()).date()
    except ValueError as error:
        raise SiteError(f"新点全文搜索结果的发布时间无效：{webdate}") from error

    number = record.get("categorynum")
    code = number.strip() if isinstance(number, str) else ""
    category_name = record.get("categoryname")
    category = category_name.strip() if isinstance(category_name, str) else ""
    category = category or CATEGORIES.get(code, code) or "未标注"

    # Follow the same details URL as the search page's geturl handler.
    try:
        link = urljoin(SEARCH_URL, link_url.strip())
        parts = urlsplit(link)
        if parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None:
            raise ValueError(link)
    except ValueError as error:
        raise SiteError("新点全文搜索结果的详情链接无效") from error
    if "/jyxx/" in parts.path:
        identifier = record.get("infoid")
        if not isinstance(identifier, str) or not identifier.strip() or not code:
            raise SiteError("新点交易公告缺少详情编号或栏目编号")
        query = urlencode({"infoid": identifier.strip(), "categorynum": code})
        link = f"{ORIGIN}/noticeDetails_jyxx.html?{query}"
    return Notice(title, published, category, link)
