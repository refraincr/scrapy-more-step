import unittest
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

from procurement_collector import jiangxi_procurement
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import CollectionSource, Notice, SourceEvent
from procurement_collector.sunshine_uia import ReaderReply, ReaderRow, Request


BASE = "https://zfcg.jxf.gov.cn/maincms-web/articleJx?type=article&id="
FIRST = BASE + "836661f4-9ba9-4bc2-917d-8b3cc87f3732"
SECOND = BASE + "cdc055c3-f0e0-4ed0-b20b-27488880ef94"
START = date(2026, 12, 1)
END = date(2026, 12, 9)
INTENT = "某单位办公桌椅及机房改造政府采购意向公告"


def row(title: str, *, day: str = "2026-12-09", category: str = "", url: str = "") -> ReaderRow:
    return {"title": title, "day": day, "category": category, "url": url, "identity": title, "error": ""}


class JiangxiProcurementTests(unittest.TestCase):
    def test_source_can_be_selected_independently(self) -> None:
        self.assertEqual(SOURCE_BUILDERS["江西省政府采购网"](START, END, 2).name, "江西省政府采购网")

    def test_title_screening_and_pagination_export_one_row_per_notice(self) -> None:
        @contextmanager
        def open_search(url: str) -> Iterator[Request]:
            self.assertEqual(url, "https://zfcg.jxf.gov.cn/maincms-web/fullSearchingJx")
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [
                    row(INTENT),
                    row("某单位12月政府采购意向公告"),
                    row("机房改造旧公告", day="2026-11-30", category="采购公告", url=SECOND),
                ], "last": False},
                "open 1": {},
                "detail": {"url": FIRST},
                "return": {},
                "next 2": {},
                "read 2": {"rows": [
                    row(INTENT, url=FIRST),
                    row("机房升级", day="2026-12-01", category="采购公告", url=SECOND),
                ], "last": False},
            }
            yield replies.__getitem__

        with TemporaryDirectory() as directory:
            settings = CollectionSettings(
                START, END, 2, Path(directory), keywords=("机房",), model=None,
            )
            result = run_collection(settings, report=lambda _: None, sources=[
                jiangxi_procurement.source(START, END, 2, open_search=open_search),
            ])
            self.assertEqual(result.status, CollectionStatus.COMPLETE)
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(result.row_count, 2)
                self.assertEqual(sheet["A2"].value, INTENT)
                self.assertEqual(sheet["B2"].value, END)
                self.assertEqual(sheet["C2"].value, "江西省政府采购网")
                self.assertEqual(sheet["D2"].value, "采购意向")
                self.assertEqual(getattr(sheet["E2"].hyperlink, "target", None), FIRST)
                self.assertEqual(sheet["B3"].value, START)
                self.assertEqual(sheet["D3"].value, "采购公告")
                self.assertEqual(getattr(sheet["E3"].hyperlink, "target", None), SECOND)
            finally:
                workbook.close()

    def test_unreadable_matching_notices_mark_source_partial_and_preserve_other_rows(self) -> None:
        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [
                    row("机房改造，类型待定", url=FIRST),
                    row("另一个机房改造公告", category="变更公告"),
                    row(INTENT, category="变更公告", url=SECOND),
                ], "last": True},
                "open 2": {},
                "detail": {"waiting": "站点尚未显示详情"},
                "return": {},
            }
            yield replies.__getitem__

        logs: list[str] = []
        with TemporaryDirectory() as directory, patch.object(jiangxi_procurement, "WAIT_SECONDS", 0):
            settings = CollectionSettings(START, END, 1, Path(directory), keywords=("机房",), model=None)
            result = run_collection(settings, report=logs.append, sources=[
                jiangxi_procurement.source(START, END, 1, open_search=open_search),
            ])
            self.assertEqual(result.status, CollectionStatus.PARTIAL)
            self.assertEqual(result.row_count, 1)
            self.assertTrue(any("类型待定" in log and "无法确认公告类型" in log for log in logs))
            self.assertTrue(any("另一个机房改造公告" in log and "站点尚未显示详情" in log for log in logs))
            workbook = load_workbook(result.workbook)
            try:
                self.assertEqual(workbook["采集结果"]["D2"].value, "变更公告")
            finally:
                workbook.close()

    def test_unconfirmed_query_reports_reason_and_continues_to_another_source(self) -> None:
        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"waiting": "站点提示 安全验证"},
            }
            yield replies.__getitem__

        def other() -> Generator[SourceEvent, None, None]:
            yield Notice("机房改造", END, "采购公告", FIRST)

        logs: list[str] = []
        with TemporaryDirectory() as directory, patch.object(jiangxi_procurement, "WAIT_SECONDS", 0):
            settings = CollectionSettings(START, END, 1, Path(directory), keywords=("机房",), model=None)
            result = run_collection(settings, report=logs.append, sources=[
                jiangxi_procurement.source(START, END, 1, open_search=open_search),
                CollectionSource("另一公告来源", other),
            ])
            self.assertEqual(result.status, CollectionStatus.PARTIAL)
            self.assertEqual(result.row_count, 1)
            self.assertTrue(any("江西省政府采购网" in log and "已完成 0 页" in log and "安全验证" in log for log in logs))
