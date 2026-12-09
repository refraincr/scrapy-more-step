import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector import intermediary
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection


ORIGIN = "https://jxswszjcs.jxzwfww.gov.cn"


def listing(title: str, published: str, deadline: str, code: str) -> dict[str, str]:
    return {
        "projectName": title,
        "publishDate": published,
        "signUpEndTime": deadline,
        "projectCode": code,
        "serviceType": "工程设计",
        "signUpStatusName": "报名结束",
    }


def result_page(records: list[dict[str, str]], index: int, total_pages: int) -> str:
    return json.dumps({
        "code": "200",
        "data": {"purProjectList": {"content": records, "number": index, "totalPages": total_pages}},
    })


class IntermediaryCollectionTests(unittest.TestCase):
    def test_exports_keyword_matches_by_publication_date_within_the_page_limit(self) -> None:
        pages = {
            0: result_page([
                listing("监控系统升级设计", "2026-12-08", "2026-12-11 17:30:00", "new"),
                listing("家具采购方案", "2026-12-08", "2026-12-11 17:30:00", "irrelevant"),
            ], 0, 3),
            2: result_page([
                listing("监控平台工程监理", "2026-12-07", "2026-12-10 17:30:00", "old"),
                listing("监控平台改造", "2026-12-06", "2026-12-08 17:30:00", "outside-range"),
            ], 1, 3),
        }
        page_numbers: list[int] = []

        def send(request: Request) -> str:
            self.assertEqual(request.full_url, f"{ORIGIN}/jx-zjcs-pub/api/purchaseNotice/rest")
            self.assertEqual(request.get_header("Referer"), f"{ORIGIN}/jx-zjcs-qt/purchaseNotice/list")
            body = request.data
            assert isinstance(body, bytes)
            query = json.loads(body)
            self.assertEqual(query["divisionCode"], "360200")
            self.assertIs(query["showCurrentDiv"], False)
            self.assertEqual(query["publishDateBegin"], "2026-12-07")
            self.assertEqual(query["publishDateEnd"], "2026-12-08")
            self.assertEqual(query["signUpStatus"], "")
            number = int(query["pageNumber"])
            page_numbers.append(number)
            return pages[number]

        start, end = date(2026, 12, 7), date(2026, 12, 8)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(start, end, 2, Path(directory), keywords=("监控",), model=None),
                sources=(intermediary.source(start, end, 2, send=send),),
                report=messages.append,
            )
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values)[1:], [
                    ("监控系统升级设计", end, "江西省网上中介服务超市", "采购公告",
                     f"{ORIGIN}/jx-zjcs-qt/purchaseNotice/view/new", "仅初筛"),
                    ("监控平台工程监理", start, "江西省网上中介服务超市", "采购公告",
                     f"{ORIGIN}/jx-zjcs-qt/purchaseNotice/view/old", "仅初筛"),
                ])
                self.assertEqual(sheet["E2"].hyperlink.target, sheet["E2"].value)
            finally:
                workbook.close()

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(page_numbers, [0, 2])
        self.assertIn("江西省网上中介服务超市 · 景德镇市 · 第 2 页（最多 2 页）", messages)
