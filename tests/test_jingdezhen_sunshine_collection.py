import unittest
from collections.abc import Generator
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

from procurement_collector import jingdezhen_sunshine as sunshine
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import CollectionSource, Notice, PageProgress
from procurement_collector.sunshine_browser import Listing, Row


DAY = date(2026, 12, 9)


class BrowserFixture:
    def __init__(self, *listings: Listing) -> None:
        self.listings = {listing.page: listing for listing in listings}
        self.page = 1
        self.advances: list[int] = []

    def read(self) -> Listing:
        return self.listings[self.page]

    def advance(self, page: int) -> None:
        self.advances.append(page)
        self.page = page


class SunshineCollectionTests(unittest.TestCase):
    def test_exports_unique_matches_and_counts_every_valid_notice_at_last_page(self) -> None:
        first = Row("视频监控设备", "2026-12-09", "采购", "/notice/101")
        older = Row("历史监控设备", "2026-12-08", "采购", "/notice/102")
        duplicate = Row(first.title, first.published, first.category, "https://jdzygcg.com/notice/101/")
        correction = Row("监控设备更正", "2026-12-09", "变更", "/notice/103")
        browser = BrowserFixture(
            Listing(1, (first, older), 3, False, False),
            Listing(2, (duplicate, correction), 3, True, False),
        )
        self.assertEqual(SOURCE_BUILDERS[sunshine.SOURCE](DAY, DAY, 2).name, sunshine.SOURCE)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(DAY, DAY, 2, Path(directory), keywords=("监控",), model=None),
                report=messages.append,
                sources=(sunshine.source(DAY, DAY, 2, report=messages.append,
                                         open_window=lambda _url: nullcontext(browser)),),
            )
            book = load_workbook(result.workbook)
            try:
                sheet = book["采集结果"]
                self.assertEqual([sheet["A2"].value, sheet["A3"].value], [first.title, correction.title])
                self.assertEqual([sheet["D2"].value, sheet["D3"].value], ["采购公告", "变更公告"])
                self.assertEqual(sheet["E2"].hyperlink.target, "https://www.jdzygcg.com/notice/101")
            finally:
                book.close()
        self.assertTrue(result.complete)
        self.assertEqual(browser.advances, [2])
        self.assertIn(f"{sunshine.SOURCE} · 已到末页 · 核对 3 条公告", messages)

    def test_repeated_batch_times_out_without_losing_prior_notices(self) -> None:
        rows = (Row("视频监控设备", "2026-12-09", "采购", "/notice/101"),)
        repeated = (Row(rows[0].title, rows[0].published, rows[0].category, "https://jdzygcg.com/notice/101/"),)
        browser = BrowserFixture(Listing(1, rows, 2, False, True), Listing(2, repeated, 2, False, True))

        def other_source() -> Generator[Notice, None, None]:
            yield Notice("其他监控设备", DAY, "采购公告", "https://example.com/notice/1")

        messages: list[str] = []
        with TemporaryDirectory() as directory, patch.object(sunshine, "WAIT_SECONDS", 0):
            result = run_collection(
                CollectionSettings(DAY, DAY, 3, Path(directory), keywords=("监控",), model=None),
                report=messages.append,
                sources=(sunshine.source(DAY, DAY, 3, open_window=lambda _url: nullcontext(browser)),
                         CollectionSource("其他来源", other_source)),
            )
        self.assertEqual(browser.advances, [2])
        self.assertEqual(result.row_count, 2)
        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertIn(
            f"{sunshine.SOURCE} · 未完成 · 公告搜索 · 第 2 页 · 已完成 1 页 · 等待第 2 页超时 · 翻页后重复返回同一批公告",
            messages,
        )

    def test_skips_invalid_fields_and_continues_when_sort_order_is_no_longer_guaranteed(self) -> None:
        broken = Row("无类型监控设备", "2026-12-09", "", "/notice/101")
        old = Row("历史设备", "2026-12-08", "采购", "/notice/102")
        new = Row("室外监控设备", "2026-12-09", "采购", "/notice/103")
        browser = BrowserFixture(Listing(1, (broken, old), 3, False, True), Listing(2, (new,), 3, True, True))
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(DAY, DAY, 2, Path(directory), keywords=("监控",), model=None),
                report=messages.append,
                sources=(sunshine.source(DAY, DAY, 2, open_window=lambda _url: nullcontext(browser)),),
            )
        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual(result.row_count, 1)
        self.assertEqual(browser.advances, [2])
        self.assertTrue(any("缺少公告类型" in message for message in messages))
        self.assertTrue(any("页面显示共 3 条" in message for message in messages))

    def test_finishes_the_current_page_before_stopping_at_the_date_boundary(self) -> None:
        rows = (
            Row("当天设备", "2026-12-09", "采购", "/notice/101"),
            Row("历史设备", "2026-12-08", "采购", "/notice/102"),
        )
        browser = BrowserFixture(Listing(1, rows, 5, False, True))
        messages: list[str] = []
        events = list(sunshine.source(DAY, DAY, 3, report=messages.append,
                                      open_window=lambda _url: nullcontext(browser)).read())
        self.assertEqual(events[-1], PageProgress("公告搜索", 1, 3, finished=True))
        self.assertEqual(browser.advances, [])
        self.assertIn(f"{sunshine.SOURCE} · 已越过开始日期 2026-12-09", messages)
