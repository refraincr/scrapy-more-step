"""Read the public 江西省网上中介服务超市 purchase notice list."""

import json
from collections.abc import Callable, Generator
from datetime import date, datetime
from http.client import HTTPException
from threading import Event
from urllib.parse import quote, urlsplit
from urllib.request import Request

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent, fetch_text

SOURCE = "江西省网上中介服务超市"
QUERY = "景德镇市"
ORIGIN = "https://jxswszjcs.jxzwfww.gov.cn"
HOME_URL = f"{ORIGIN}/jx-zjcs-qt/home"
NOTICE_URL = f"{ORIGIN}/jx-zjcs-qt/purchaseNotice"
RESULTS_URL = f"{ORIGIN}/jx-zjcs-pub/api/purchaseNotice/rest"
PAGE_INTERVAL_SECONDS = 1
HOMEPAGE_RETRY_SECONDS = 3

SendSearchRequest = Callable[[Request], str]


class _HomepageRedirect(SiteError):
    """The list request ended at the site's homepage."""


def _reject_homepage(url: str) -> None:
    address = urlsplit(url)._replace(query="", fragment="").geturl().rstrip("/")
    if address == HOME_URL:
        raise _HomepageRedirect("列表请求跳转到站点首页")


def _fetch_list(request: Request) -> str:
    return fetch_text(request, validate_url=_reject_homepage)


def source(
    start: date, end: date, max_pages: int, *, send: SendSearchRequest = _fetch_list, stop: Event | None = None,
) -> CollectionSource:
    return CollectionSource(SOURCE, lambda: _read_notices(start, end, max_pages, send, stop or Event()))


def _read_notices(
    start: date, end: date, max_pages: int, send: SendSearchRequest, stop: Event,
) -> Generator[SourceEvent, None, None]:
    for page_number in range(1, max_pages + 1):
        yield PageProgress(QUERY, page_number, max_pages)
        if stop.is_set() or (page_number > 1 and stop.wait(PAGE_INTERVAL_SECONDS)):
            return
        page = _load_page(start, end, page_number, send, stop)
        if page is None:
            return
        records, total_pages = page
        for record in records:
            try:
                notice = _parse_notice(record)
            except SiteError as error:
                yield error
                continue
            yield notice
        yield PageProgress(QUERY, page_number, max_pages, finished=True)
        if page_number >= total_pages:
            break


def _load_page(
    start: date, end: date, page_number: int, send: SendSearchRequest, stop: Event,
) -> tuple[list[object], int] | None:
    # The search button sends 0. The pager sends the displayed page number.
    request_page = 0 if page_number == 1 else page_number
    query = {
        "projectName": "", "serviceType": "", "divisionCode": "360200", "purOrgName": "",
        "publishDateBegin": start.isoformat(), "publishDateEnd": end.isoformat(),
        "selectType": "", "projectType": "", "pageNumber": request_page,
        "selectModeType": "", "showCurrentDiv": False, "signUpStatus": "",
    }
    request = Request(RESULTS_URL, data=json.dumps(query).encode(), headers={
        "Referer": f"{NOTICE_URL}/list",
        "Origin": ORIGIN,
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    try:
        try:
            body = send(request)
        except _HomepageRedirect:
            if stop.wait(HOMEPAGE_RETRY_SECONDS):
                return None
            body = send(request)
    except (OSError, HTTPException, UnicodeError) as error:
        raise SiteError(f"无法读取采购公告列表（{error}）") from error
    try:
        response = json.loads(body)
        if response["code"] != "200":
            raise SiteError(f"采购公告列表查询失败（状态 {response['code']}）")
        page = response["data"]["purProjectList"]
        records = page["content"]
        response_index = page["number"]
        total_pages = page["totalPages"]
    except (ValueError, KeyError, TypeError) as error:
        raise SiteError("无法解析采购公告列表") from error
    if type(response_index) is not int or response_index != page_number - 1:
        raise SiteError("采购公告列表返回的页码与请求不一致")
    if type(total_pages) is not int or total_pages < 0 or not isinstance(records, list):
        raise SiteError("采购公告列表的分页数据无效")
    return records, total_pages


def _parse_notice(record: object) -> Notice:
    if not isinstance(record, dict):
        raise SiteError("采购公告列表包含无效的公告")
    title = record.get("projectName")
    published = record.get("publishDate")
    code = record.get("projectCode")
    if not isinstance(title, str) or not title.strip() or not isinstance(code, str) or not code.strip():
        raise SiteError("采购公告缺少标题或项目编号")
    if not isinstance(published, str):
        raise SiteError("采购公告缺少发布时间")
    try:
        day = datetime.fromisoformat(published.strip()).date()
    except ValueError as error:
        raise SiteError(f"采购公告的发布时间无效（{published}）") from error
    identifier = code.strip()
    if identifier in (".", ".."):
        raise SiteError("采购公告的项目编号无效")
    link = f"{NOTICE_URL}/view/{quote(identifier, safe='')}"
    return Notice(title.strip(), day, "采购公告", link)
