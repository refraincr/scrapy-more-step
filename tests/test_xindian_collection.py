import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector import heimao, xindian
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import CollectionSource
from test_collection import ORIGINAL, SEARCH, listing as heimao_listing, search_page


def result_page(records: list[dict[str, str]], total: int) -> str:
    return json.dumps({"code": 200, "content": json.dumps({"result": {"records": records, "totalcount": total}})})


def listing(title: str, day: str, category: str, identifier: str) -> dict[str, str]:
    return {
        "title": title,
        "webdate": f"2026-12-{day} 23:59:59",
        "infodate": "2026-12-09 00:00:00",
        "categorynum": category,
        "infoid": identifier,
        "linkurl": f"/jyxx/{category[:6]}/{category}/{identifier}.html",
        "content": "摘要包含网络，关键词初筛只读取标题。",
    }


class XindianCollectionTests(unittest.TestCase):
    def test_exports_notice_types_and_both_publication_dates_from_full_text_search(self) -> None:
        rows = [
            listing("网络系统采购", "09", "002002001", "too-new"),
            listing("信息<em>网</em><em>络</em>设备采购", "08", "002002002", "correction"),
            listing("普通家具采购", "08", "002002001", "no-match"),
            listing("网络系统中标公示", "07", "002003004", "award"),
            listing("网络设备采购", "06", "002002001", "too-old"),
        ]
        requests: list[int] = []

        def send(request: Request) -> str:
            self.assertEqual(request.full_url,
                             "https://www.etrading.cn/inteligentsearch_wz/rest/esinteligentsearch/getFullTextDataNew")
            self.assertEqual(request.get_header("Referer"),
                             "https://www.etrading.cn/search/fullsearch.html?wd=%E6%99%AF%E5%BE%B7%E9%95%87&cate=")
            body = request.data
            assert isinstance(body, bytes)
            payload = json.loads(body)
            self.assertEqual(unquote(payload["wd"]), "景德镇")
            self.assertEqual(payload["fields"], "title;content")
            self.assertEqual(payload["condition"], [])
            self.assertEqual(json.loads(payload["sort"]), {"webdate": 0})
            requests.append(payload["pn"])
            return result_page(rows, 5)

        messages: list[str] = []
        start = date(2026, 12, 7)
        end = date(2026, 12, 8)
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(start, end, 3, Path(directory), keywords=("网络",), model=None),
                sources=(xindian.source(start, 3, send=send),),
                report=messages.append,
            )
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values)[1:], [
                    ("信息网络设备采购", end, "新点电子交易平台", "澄清/变更公告",
                     "https://www.etrading.cn/noticeDetails_jyxx.html?infoid=correction&categorynum=002002002", "仅初筛"),
                    ("网络系统中标公示", start, "新点电子交易平台", "中标/流标公示",
                     "https://www.etrading.cn/noticeDetails_jyxx.html?infoid=award&categorynum=002003004", "仅初筛"),
                ])
                self.assertEqual(sheet["E2"].hyperlink.target, sheet["E2"].value)
            finally:
                workbook.close()

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(requests, [0])
        self.assertIn("新点电子交易平台 · 景德镇 · 第 1 页（最多 3 页）", messages)

    def test_source_page_limit_and_date_cutoff_in_a_combined_workbook(self) -> None:
        pages = {
            0: [listing("网络采购公告", "08", "002002001", f"first-{index}") for index in range(10)],
            10: [listing("网络变更公告", "07", "002002002", "second")]
            + [listing("网络采购公告", "06", "002002001", f"old-{index}") for index in range(9)],
        }

        def fetch(url: str) -> str:
            self.assertEqual(url, SEARCH)
            return search_page(heimao_listing(ORIGINAL, "网络采购公告", "2026-12-08", "采购公告"))

        for limit, expected_offsets, total_rows in ((1, [0], 11), (3, [0, 10], 12)):
            with self.subTest(limit=limit), TemporaryDirectory() as directory:
                offsets: list[int] = []

                def send(request: Request) -> str:
                    body = request.data
                    assert isinstance(body, bytes)
                    offset = json.loads(body)["pn"]
                    offsets.append(offset)
                    return result_page(pages[offset], 30)

                start = date(2026, 12, 7)
                result = run_collection(
                    CollectionSettings(start, date(2026, 12, 8), limit, Path(directory),
                                       keywords=("网络",), model=None),
                    sources=(CollectionSource(heimao.SOURCE, lambda: heimao.read_notices(fetch, 1)),
                             xindian.source(start, limit, send=send)),
                    report=lambda _: None,
                )
                self.assertEqual(result.status, CollectionStatus.COMPLETE)
                self.assertEqual(result.row_count, total_rows)
                self.assertEqual(offsets, expected_offsets)
                workbook = load_workbook(result.workbook)
                try:
                    sheet = workbook["采集结果"]
                    self.assertEqual(sheet["C2"].value, "黑猫电子招采")
                    self.assertEqual(sheet.cell(total_rows + 1, 3).value, "新点电子交易平台")
                finally:
                    workbook.close()
