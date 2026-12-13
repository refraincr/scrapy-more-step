"""Read the public 江西省机电设备招标有限公司 bid notice searches."""

import json
from collections.abc import Callable, Generator
from datetime import date, datetime
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import Request

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent, fetch_text


SOURCE = "江西省机电设备招标有限公司"
QUERIES = ("景德镇", "珠山区", "浮梁县", "乐平市", "昌江区")
ORIGIN = "http://www.jxbidding.com"
ENTRY = f"{ORIGIN}/notice/bid/list/2"
RESULTS_URL = "http://118.31.74.217:9000/website/notice/page"
PAGE_SIZE = 10

SendSearchRequest = Callable[[Request], str]


def source(_start: date, _end: date, max_pages: int, *, send: SendSearchRequest = fetch_text) -> CollectionSource:
    return CollectionSource(SOURCE, lambda: _read_notices(max_pages, send))


def _read_notices(max_pages: int, send: SendSearchRequest) -> Generator[SourceEvent, None, None]:
    for query in QUERIES:
        for page_number in range(1, max_pages + 1):
            yield PageProgress(query, page_number, max_pages)
            records, total_records = _load_page(query, page_number, send)
            for record in records:
                try:
                    notice = _parse_notice(record)
                except SiteError as error:
                    yield error
                    continue
                if query == "昌江区" and "南昌" in notice.title:
                    continue
                yield notice
            yield PageProgress(query, page_number, max_pages, finished=True)
            if page_number * PAGE_SIZE >= total_records:
                break


def _load_page(query: str, page_number: int, send: SendSearchRequest) -> tuple[list[object], int]:
    params = urlencode({"noticeType": 2, "keyword": query, "page": page_number, "size": PAGE_SIZE})
    request = Request(f"{RESULTS_URL}?{params}", headers={
        "Origin": ORIGIN, "Referer": ENTRY, "Accept": "application/json",
    })
    try:
        body = send(request)
    except (OSError, HTTPException, UnicodeError) as error:
        raise SiteError(f"无法读取招标公告列表（{error}）") from error
    try:
        response = json.loads(body)
        if response["success"] is not True or response["code"] != "0":
            raise SiteError(f"招标公告列表查询失败（状态 {response['code']}）")
        records = response["data"]["records"]
        total_records = response["data"]["total"]
    except (ValueError, KeyError, TypeError) as error:
        raise SiteError("无法解析招标公告列表") from error
    if not isinstance(records, list) or type(total_records) is not int or total_records < 0:
        raise SiteError("招标公告列表的分页数据无效")
    return records, total_records


def _parse_notice(record: object) -> Notice:
    if not isinstance(record, dict):
        raise SiteError("招标公告列表包含无效的公告")
    # The list displays projectName as the title. Publication date comes from noticeReleaseTime.
    title = record.get("projectName")
    identifier = record.get("bid")
    published = record.get("noticeReleaseTime")
    if not isinstance(title, str) or not title.strip() or type(identifier) is not int or identifier < 1:
        raise SiteError("招标公告缺少标题或公告编号")
    if not isinstance(published, str):
        raise SiteError("招标公告缺少发布时间")
    try:
        day = datetime.fromisoformat(published.strip()).date()
    except ValueError as error:
        raise SiteError(f"招标公告的发布时间无效（{published}）") from error
    return Notice(title.strip(), day, "招标公告", f"{ORIGIN}/notice/bid/detail/{identifier}")
