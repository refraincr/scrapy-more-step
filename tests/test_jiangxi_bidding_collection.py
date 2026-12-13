import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector import jiangxi_bidding
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection


SOURCE = "江西省机电设备招标有限公司"
ENTRY = "http://www.jxbidding.com/notice/bid/list/2"
DETAILS = "http://www.jxbidding.com/notice/bid/detail"


def listing(identifier: int, title: str, published: str, *, notice_title: str = "采购公告") -> dict[str, int | str]:
    return {
        "bid": identifier, "noticeType": 2, "projectName": title, "noticeTitle": notice_title,
        "noticeContent": "监控设备仅出现在正文摘要", "noticeStartTime": "2026-12-06 00:00:00",
        "noticeReleaseTime": f"{published} 09:00:00",
    }


class JiangxiBiddingCollectionTests(unittest.TestCase):
    def test_exports_unique_keyword_matches_from_five_independently_paginated_searches(self) -> None:
        shared = listing(101, "景德镇市珠山区监控升级", "2026-12-08")
        queries = ("景德镇", "珠山区", "浮梁县", "乐平市", "昌江区")
        pages = {
            ("景德镇", 1): [shared, listing(102, "家具采购", "2026-12-08", notice_title="监控")],
            ("景德镇", 2): [listing(103, "景德镇监控采购", "2026-12-06")],
            ("珠山区", 1): [shared],
            ("珠山区", 2): [
                listing(104, "珠山区监控采购", "2026-12-07"),
                listing(111, "南昌大学珠山区校区监控采购", "2026-12-07"),
            ],
            ("浮梁县", 1): [listing(105, "浮梁县监控采购", "2026-12-09")],
            ("浮梁县", 2): [listing(106, "浮梁县监控采购", "2026-12-08")],
            ("乐平市", 1): [listing(107, "乐平市监控建设", "2026-12-07")],
            ("乐平市", 2): [listing(108, "乐平市家具采购", "2026-12-08")],
            ("昌江区", 1): [
                listing(109, "南昌市监控系统升级", "2026-12-07"),
                listing(112, "南昌大学昌江区校区监控采购", "2026-12-07"),
            ],
            ("昌江区", 2): [
                listing(110, "昌江区监控采购", "2026-12-08"),
                listing(113, "监控系统升级", "2026-12-08", notice_title="南昌"),
            ],
        }
        requests: list[tuple[str, int]] = []

        def send(request: Request) -> str:
            url = urlsplit(request.full_url)
            self.assertEqual((url.scheme, url.netloc, url.path), ("http", "118.31.74.217:9000", "/website/notice/page"))
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.get_header("Referer"), ENTRY)
            query = parse_qs(url.query)
            self.assertEqual(query.pop("noticeType"), ["2"])
            self.assertEqual(query.pop("size"), ["10"])
            key = (query.pop("keyword")[0], int(query.pop("page")[0]))
            self.assertEqual(query, {})
            requests.append(key)
            return json.dumps({"success": True, "code": "0", "data": {"total": 30, "records": pages[key]}})

        start, end = date(2026, 12, 7), date(2026, 12, 8)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(start, end, 2, Path(directory), keywords=("监控",), model=None),
                sources=(jiangxi_bidding.source(start, end, 2, send=send),),
                report=messages.append,
            )
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values)[1:], [
                    ("景德镇市珠山区监控升级", end, SOURCE, "招标公告", f"{DETAILS}/101", "仅初筛"),
                    ("珠山区监控采购", start, SOURCE, "招标公告", f"{DETAILS}/104", "仅初筛"),
                    ("南昌大学珠山区校区监控采购", start, SOURCE, "招标公告", f"{DETAILS}/111", "仅初筛"),
                    ("浮梁县监控采购", end, SOURCE, "招标公告", f"{DETAILS}/106", "仅初筛"),
                    ("乐平市监控建设", start, SOURCE, "招标公告", f"{DETAILS}/107", "仅初筛"),
                    ("昌江区监控采购", end, SOURCE, "招标公告", f"{DETAILS}/110", "仅初筛"),
                    ("监控系统升级", end, SOURCE, "招标公告", f"{DETAILS}/113", "仅初筛"),
                ])
                self.assertEqual(sheet["E2"].hyperlink.target, f"{DETAILS}/101")
            finally:
                workbook.close()

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(requests, [(query, page) for query in queries for page in (1, 2)])
        for query in queries:
            self.assertIn(f"{SOURCE} · {query} · 第 2 页（最多 2 页）", messages)
