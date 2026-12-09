import json
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector import jiangxi_emall
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection


SOURCE = "江西省政府采购电子卖场"
ORIGIN = "https://www.jxemall.com"
DETAILS = f"{ORIGIN}/luban/bidding/detail"
JINGDEZHEN = ("360200", "360202", "360203", "360222", "360281", "360291", "360292", "360293", "360299")
PROVINCE = ("369900",)
CHINA_TIME = timezone(timedelta(hours=8))


def listing(identifier: str, title: str, district: str, published: str, deadline: str) -> dict[str, int | str]:
    return {
        "requisitionId": identifier, "type": "BIDDING_INVITATION", "title": title, "districtName": district,
        "pubTimestamp": int(datetime.fromisoformat(published).replace(tzinfo=CHINA_TIME).timestamp()) * 1000,
        "endTimestamp": int(datetime.fromisoformat(deadline).replace(tzinfo=CHINA_TIME).timestamp()) * 1000,
        "orgName": "监控中心",
    }


class JiangxiEmallCollectionTests(unittest.TestCase):
    def test_exports_both_regions_with_separate_page_limits_and_publication_dates(self) -> None:
        last_day = "2026-12-08T23:59:59"
        first_day = "2026-12-07T00:00:01"
        later = "2026-12-12T18:00:00"
        shared = listing("102", "监控设备竞价采购", "珠山区", first_day, later)
        pages = {
            (JINGDEZHEN, 1): [listing("101", "办公椅采购", "乐平市", last_day, later)],
            (JINGDEZHEN, 2): [shared],
            (PROVINCE, 1): [
                listing("103", "监控设备采购", "江西省本级", "2026-12-09T00:00:00", later),
                listing("104", "视频监控采购", "江西省本级", last_day, later),
            ],
            (PROVINCE, 2): [
                shared,
                listing("105", "监控升级采购", "江西省本级", "2026-12-06T23:59:59", last_day),
            ],
        }
        requests: list[tuple[tuple[str, ...], int]] = []

        def send(request: Request) -> str:
            self.assertEqual(request.full_url, f"{ORIGIN}/api/sparta/announcement/listNewest")
            self.assertEqual(request.get_method(), "POST")
            self.assertTrue((request.get_header("Referer") or "").startswith(
                f"{ORIGIN}/luban/bidding/newest?tradeModel=BIDDING&tradeStyle=BIDDING"
            ))
            body = request.data
            assert isinstance(body, bytes)
            query = json.loads(body)
            self.assertEqual(query["tradeModel"], "BIDDING")
            self.assertEqual(query["instanceCodes"], ["JXWSCS", "JXDDCG", "JXXYGH", "JXFWGC"])
            self.assertEqual(query["stateList"], [3, 4, 5, 6, 7, 10, 12, 50])
            self.assertEqual(query["backCategoryName"], "")
            self.assertEqual(query["sortField"], "ANNOUNCEMENT_PUBLISH_TIME")
            self.assertEqual(query["sortMethod"], "DESC")
            self.assertEqual(query["pageSize"], 16)
            key = (tuple(query["districtCodeList"]), query["pageNo"])
            requests.append(key)
            return json.dumps({"success": True, "result": {"list": pages[key], "total": 64}})

        self.assertIs(SOURCE_BUILDERS[SOURCE], jiangxi_emall.source)
        start, end = date(2026, 12, 7), date(2026, 12, 8)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            output = Path(directory)
            result = run_collection(
                CollectionSettings(start, end, 2, output, keywords=("监控",), model=None),
                sources=(jiangxi_emall.source(start, end, 2, send=send),),
                report=messages.append,
            )
            self.assertEqual(list(output.glob("*.xlsx")), [result.workbook])
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                jingdezhen_link = f"{DETAILS}?requisitionId=102&type=BIDDING_INVITATION"
                province_link = f"{DETAILS}?requisitionId=104&type=BIDDING_INVITATION"
                self.assertEqual(list(sheet.values)[1:], [
                    ("[珠山区] 监控设备竞价采购", start, SOURCE, "竞价公告", jingdezhen_link, "仅初筛"),
                    ("[江西省本级] 视频监控采购", end, SOURCE, "竞价公告", province_link, "仅初筛"),
                ])
                self.assertEqual(sheet["E2"].hyperlink.target, jingdezhen_link)
                self.assertEqual(sheet["E3"].hyperlink.target, province_link)
            finally:
                workbook.close()

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(requests, [(districts, page) for districts in (JINGDEZHEN, PROVINCE) for page in (1, 2)])
        for region_name in ("景德镇市", "江西省本级"):
            self.assertIn(f"{SOURCE} · {region_name} · 第 2 页（最多 2 页）", messages)

    def test_stops_an_older_region_early_and_still_collects_the_next_region(self) -> None:
        pages = {
            (JINGDEZHEN, 1): [
                listing("201", "监控设备采购", "昌江区", "2026-12-06T23:59:59", "2026-12-08T00:00:00"),
            ],
            (PROVINCE, 1): [
                listing("202", "监控设备采购", "江西省本级", "2026-12-07T00:00:00", "2026-12-12T00:00:00"),
            ],
            (PROVINCE, 2): [],
        }
        requests: list[tuple[tuple[str, ...], int]] = []

        def send(request: Request) -> str:
            body = request.data
            assert isinstance(body, bytes)
            query = json.loads(body)
            key = (tuple(query["districtCodeList"]), query["pageNo"])
            requests.append(key)
            return json.dumps({"success": True, "result": {"list": pages[key], "total": 64}})

        day = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(day, day, 3, Path(directory), keywords=("监控",), model=None),
                sources=(jiangxi_emall.source(day, day, 3, send=send),),
                report=lambda _message: None,
            )

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(result.row_count, 1)
        self.assertEqual(requests, [(JINGDEZHEN, 1), (PROVINCE, 1), (PROVINCE, 2)])
