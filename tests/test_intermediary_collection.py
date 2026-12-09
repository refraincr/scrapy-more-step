import json
import unittest
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from datetime import date
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.request import Request
from urllib.response import addinfourl

from openpyxl import load_workbook

from procurement_collector import intermediary
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import CollectionSource, Notice, SourceEvent


ORIGIN = "https://jxswszjcs.jxzwfww.gov.cn"
HOME = f"{ORIGIN}/jx-zjcs-qt/home"
RESULTS = f"{ORIGIN}/jx-zjcs-pub/api/purchaseNotice/rest"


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


def monitoring_page(page: int) -> tuple[str, str]:
    record = listing(f"监控工程 {page}", "2026-12-08", "2026-12-11", f"project-{page}")
    return RESULTS, result_page([record], page - 1, 5)


@contextmanager
def respond_to_list_requests(*fifth_page_responses: tuple[str, str]) -> Iterator[list[bytes]]:
    responses = iter([*(monitoring_page(page) for page in range(1, 5)), *fifth_page_responses])
    requests: list[bytes] = []

    def open_url(request: Request, timeout: float) -> addinfourl:
        assert isinstance(request.data, bytes)
        requests.append(request.data)
        url, body = next(responses)
        return addinfourl(BytesIO(body.encode()), Message(), url, 200)

    with patch("procurement_collector.sources.urlopen", open_url):
        yield requests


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

    def test_retries_page_five_after_a_homepage_redirect(self) -> None:
        start, end = date(2026, 12, 7), date(2026, 12, 8)
        messages: list[str] = []
        with (
            TemporaryDirectory() as directory,
            respond_to_list_requests((HOME, "<html>首页</html>"), monitoring_page(5)) as requests,
        ):
            result = run_collection(
                CollectionSettings(start, end, 5, Path(directory), keywords=("监控",), model=None),
                sources=(intermediary.source(start, end, 5),),
                report=messages.append,
            )

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(result.row_count, 5)
        self.assertEqual([json.loads(data)["pageNumber"] for data in requests], [0, 2, 3, 4, 5, 5])
        self.assertEqual(requests[-2], requests[-1])
        self.assertEqual(messages.count("江西省网上中介服务超市 · 景德镇市 · 第 5 页（最多 5 页）"), 1)

    def test_repeated_homepage_redirect_keeps_results_and_continues_other_sources(self) -> None:
        start, end = date(2026, 12, 7), date(2026, 12, 8)
        homepage = (HOME, "<html>首页</html>")
        messages: list[str] = []

        def read_later_source() -> Generator[SourceEvent, None, None]:
            yield Notice("监控设备采购", end, "采购公告", "https://example.com/notice/1")

        with TemporaryDirectory() as directory, respond_to_list_requests(homepage, homepage) as requests:
            result = run_collection(
                CollectionSettings(start, end, 5, Path(directory), keywords=("监控",), model=None),
                sources=(intermediary.source(start, end, 5), CollectionSource("其他来源", read_later_source)),
                report=messages.append,
            )
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(
                    [row[0] for row in list(workbook["采集结果"].values)[1:]],
                    ["监控工程 1", "监控工程 2", "监控工程 3", "监控工程 4", "监控设备采购"],
                )

        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual([json.loads(data)["pageNumber"] for data in requests], [0, 2, 3, 4, 5, 5])
        self.assertIn(
            "江西省网上中介服务超市 · 未完成 · 景德镇市 · 第 5 页 · 已完成 4 页 · 列表请求跳转到站点首页",
            messages,
        )

    def test_unparseable_list_without_a_homepage_redirect_keeps_parse_error(self) -> None:
        start, end = date(2026, 12, 7), date(2026, 12, 8)
        messages: list[str] = []
        with (
            TemporaryDirectory() as directory,
            respond_to_list_requests((RESULTS, "<html>首页</html>")) as requests,
        ):
            result = run_collection(
                CollectionSettings(start, end, 5, Path(directory), keywords=("监控",), model=None),
                sources=(intermediary.source(start, end, 5),),
                report=messages.append,
            )

        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual([json.loads(data)["pageNumber"] for data in requests], [0, 2, 3, 4, 5])
        self.assertIn(
            "江西省网上中介服务超市 · 未完成 · 景德镇市 · 第 5 页 · 已完成 4 页 · 无法解析采购公告列表",
            messages,
        )
