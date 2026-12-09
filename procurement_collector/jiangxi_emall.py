"""Read the public 江西省政府采购电子卖场 latest bidding list."""

import json
import os
import subprocess
from collections.abc import Callable, Generator
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request

from .sources import CollectionSource, Notice, PageProgress, SiteError, SourceEvent, fetch_text


SOURCE = "江西省政府采购电子卖场"
ORIGIN = "https://www.jxemall.com"
ENTRY = (
    f"{ORIGIN}/luban/bidding/newest?tradeModel=BIDDING&tradeStyle=BIDDING"
    "&utm=luban-polaris.luban-polaris-pc-52030.82-hunan-bidding-pc.1.ab05ead0e7b311f1b6121d443bfd4653"
)
RESULTS_URL = f"{ORIGIN}/api/sparta/announcement/listNewest"
PAGE_SIZE = 16
CHINA_TIME = timezone(timedelta(hours=8))
# The city checkbox selects both the city and its child districts.
REGIONS = (
    ("景德镇市", ("360200", "360202", "360203", "360222", "360281", "360291", "360292", "360293", "360299")),
    ("江西省本级", ("369900",)),
)

SendSearchRequest = Callable[[Request], str]


def _send_search(request: Request) -> str:
    if os.name != "nt":
        return fetch_text(request)
    # Use the Windows TLS stack for this host, which currently rejects Python's OpenSSL handshake.
    curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
    command = [str(curl), "--disable", "--silent", "--show-error", "--fail", "--max-time", "15"]
    for name, value in request.header_items():
        command.extend(("--header", f"{name}: {value}"))
    command.extend(("--data-binary", "@-", request.full_url))
    body = request.data
    if not isinstance(body, bytes):
        raise TypeError("竞价公告列表请求必须包含 JSON 请求体")
    result = subprocess.run(
        command, input=body, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise OSError(result.stderr.decode(errors="replace").strip())
    return result.stdout.decode("utf-8")


def source(start: date, _end: date, max_pages: int, *, send: SendSearchRequest = _send_search) -> CollectionSource:
    return CollectionSource(SOURCE, lambda: _read_notices(start, max_pages, send))


def _read_notices(start: date, max_pages: int, send: SendSearchRequest) -> Generator[SourceEvent, None, None]:
    for region, district_codes in REGIONS:
        for page_number in range(1, max_pages + 1):
            yield PageProgress(region, page_number, max_pages)
            records, total = _load_page(district_codes, page_number, send)
            found_older_notice = False
            for record in records:
                try:
                    notice = _parse_notice(record)
                except SiteError as error:
                    yield error
                    continue
                if notice.published < start:
                    found_older_notice = True
                    break
                yield notice
            yield PageProgress(region, page_number, max_pages, finished=True)
            if found_older_notice or not records or page_number * PAGE_SIZE >= total:
                break


def _load_page(district_codes: tuple[str, ...], page_number: int, send: SendSearchRequest) -> tuple[list[object], int]:
    query = {
        "tradeModel": "BIDDING", "categoryType": None, "backCategoryName": "", "otherSearch": "",
        "pageNo": page_number, "pageSize": PAGE_SIZE,
        "stateList": [3, 4, 5, 6, 7, 10, 12, 50],
        "instanceCodes": ["JXWSCS", "JXDDCG", "JXXYGH", "JXFWGC"],
        "sortField": "ANNOUNCEMENT_PUBLISH_TIME", "sortMethod": "DESC",
        "districtCodeList": district_codes, "administrativeDistrictCodeList": [],
    }
    request = Request(RESULTS_URL, data=json.dumps(query).encode(), headers={
        "Origin": ORIGIN, "Referer": ENTRY, "Content-Type": "application/json", "Accept": "application/json",
    })
    try:
        body = send(request)
    except (OSError, HTTPException, UnicodeError, subprocess.TimeoutExpired) as error:
        raise SiteError(f"无法读取竞价公告列表（{error}）") from error
    try:
        response = json.loads(body)
        if response["success"] is not True:
            raise SiteError(f"竞价公告列表查询失败（状态 {response.get('code')}）")
        records = response["result"]["list"]
        total = response["result"]["total"]
    except (ValueError, KeyError, TypeError) as error:
        raise SiteError("无法解析竞价公告列表") from error
    if not isinstance(records, list) or type(total) is not int or total < 0:
        raise SiteError("竞价公告列表的分页数据无效")
    return records, total


def _parse_notice(record: object) -> Notice:
    if not isinstance(record, dict):
        raise SiteError("竞价公告列表包含无效的公告")
    title = record.get("title")
    district = record.get("districtName")
    identifier = record.get("requisitionId")
    notice_type = record.get("type")
    if not isinstance(title, str) or not title.strip():
        raise SiteError("竞价公告缺少标题")
    if not isinstance(identifier, str) or not identifier or not isinstance(notice_type, str) or not notice_type:
        raise SiteError("竞价公告缺少采购单编号或类型")
    timestamp = record.get("pubTimestamp")
    if type(timestamp) is not int or timestamp <= 0:
        raise SiteError("竞价公告缺少有效的发布时间")
    try:
        published = datetime.fromtimestamp(timestamp / 1000, tz=CHINA_TIME).date()
    except (ValueError, OverflowError, OSError) as error:
        raise SiteError("竞价公告的发布时间无效") from error
    displayed_title = f"[{district}] {title.strip()}" if isinstance(district, str) and district else title.strip()
    query = urlencode({"requisitionId": identifier, "type": notice_type})
    return Notice(displayed_title, published, "竞价公告", f"{ORIGIN}/luban/bidding/detail?{query}")
