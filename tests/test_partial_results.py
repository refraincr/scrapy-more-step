import json
from collections.abc import Generator
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector.collection import CollectionSettings, run_collection
from procurement_collector.model import ModelSettings
from procurement_collector.sources import CollectionSource, Notice, PageProgress, SourceEvent


PUBLISHED = date(2026, 12, 8)
LINK = "https://example.com/notice/100"


class PartialResultsTest(TestCase):
    def test_unreadable_and_partly_readable_sources_keep_results_and_allow_later_sources(self) -> None:
        def unreadable() -> Generator[SourceEvent, None, None]:
            yield PageProgress("景德镇", 1, 2)
            raise OSError("连接超时")

        def partly_readable() -> Generator[SourceEvent, None, None]:
            yield PageProgress("珠山区", 1, 2)
            yield Notice("监控设备采购公告", PUBLISHED, "采购公告", LINK)
            yield PageProgress("珠山区", 1, 2, finished=True)
            yield PageProgress("珠山区", 2, 2)
            raise OSError("列表暂不可用")

        def healthy() -> Generator[SourceEvent, None, None]:
            yield PageProgress("景德镇", 1, 1)
            yield Notice("监控设备采购公告", PUBLISHED, "采购公告", LINK)
            yield PageProgress("景德镇", 1, 1, finished=True)

        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(PUBLISHED, PUBLISHED, 2, Path(directory), keywords=("监控",), model=None),
                sources=(
                    CollectionSource("甲站", unreadable),
                    CollectionSource("乙站", partly_readable),
                    CollectionSource("丙站", healthy),
                ),
                report=messages.append,
            )
            self.assertEqual(result.status, "部分站点未完成")
            self.assertFalse(result.complete)
            self.assertEqual(result.row_count, 2)
            self.assertEqual(list(Path(directory).glob("*.xlsx")), [result.workbook])
            with closing(load_workbook(result.workbook)) as workbook:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values)[1:], [
                    ("监控设备采购公告", PUBLISHED, "乙站", "采购公告", LINK, "仅初筛"),
                    ("监控设备采购公告", PUBLISHED, "丙站", "采购公告", LINK, "仅初筛"),
                ])
                self.assertEqual(sheet["E2"].hyperlink.target, LINK)

        self.assertIn("甲站 · 未完成 · 景德镇 · 第 1 页 · 已完成 0 页 · 连接超时", messages)
        self.assertIn("乙站 · 未完成 · 珠山区 · 第 2 页 · 已完成 1 页 · 列表暂不可用", messages)
        self.assertIn("丙站 · 景德镇 · 第 1 页（最多 1 页）", messages)

    def test_interrupt_keeps_workbook_and_skips_the_remaining_pages_and_sources(self) -> None:
        stop = Event()
        messages: list[str] = []
        reads: list[str] = []

        def first() -> Generator[SourceEvent, None, None]:
            try:
                yield PageProgress("珠山区", 1, 2)
                reads.append("甲站第 1 页")
                yield Notice("监控设备采购公告", PUBLISHED, "采购公告", LINK)
                yield PageProgress("珠山区", 1, 2, finished=True)
                yield PageProgress("珠山区", 2, 2)
                reads.append("甲站第 2 页")
            finally:
                reads.append("甲站已关闭")

        def later() -> Generator[SourceEvent, None, None]:
            reads.append("乙站第 1 页")
            yield PageProgress("景德镇", 1, 1)

        def sources() -> Generator[CollectionSource, None, None]:
            yield CollectionSource("甲站", first)
            reads.append("乙站已准备")
            yield CollectionSource("乙站", later)

        def report(message: str) -> None:
            messages.append(message)
            if message == "甲站 · 珠山区 · 第 2 页（最多 2 页）":
                stop.set()

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(PUBLISHED, PUBLISHED, 2, Path(directory), keywords=("监控",), model=None),
                sources=sources(),
                report=report,
                stop=stop,
            )
            self.assertEqual(result.status, "中断")
            self.assertFalse(result.complete)
            self.assertEqual(result.row_count, 1)
            self.assertEqual(list(Path(directory).glob("*.xlsx")), [result.workbook])
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(list(workbook["采集结果"].values)[1:], [
                    ("监控设备采购公告", PUBLISHED, "甲站", "采购公告", LINK, "仅初筛"),
                ])

        self.assertEqual(reads, ["甲站第 1 页", "甲站已关闭"])
        self.assertIn("采集已中断 · 甲站 · 珠山区 · 第 2 页 · 已完成 1 页", messages)

    def test_interrupt_keeps_approved_and_review_rows_from_started_model_requests(self) -> None:
        stop = Event()
        review_link = "https://example.com/notice/101"

        def source() -> Generator[SourceEvent, None, None]:
            yield PageProgress("景德镇", 1, 2)
            yield Notice("监控设备采购公告", PUBLISHED, "采购公告", LINK)
            yield Notice("监控维护采购公告", PUBLISHED, "采购公告", review_link)
            self.assertTrue(stop.wait(timeout=5))
            yield PageProgress("景德镇", 1, 2, finished=True)
            yield PageProgress("景德镇", 2, 2)

        def respond(request: Request, timeout: float) -> bytes:
            data = request.data
            assert isinstance(data, bytes)
            payload = json.loads(data)
            title = json.loads(payload["messages"][-1]["content"])["title"]
            if title == "监控维护采购公告":
                stop.set()
                raise TimeoutError
            return json.dumps({"choices": [{"message": {"content": "通过"}}]}).encode()

        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(PUBLISHED, PUBLISHED, 2, Path(directory), keywords=("监控",),
                                   model=ModelSettings(api_key="test-key")),
                sources=(CollectionSource("甲站", source),),
                send_model_request=respond,
                report=messages.append,
                stop=stop,
            )
            self.assertEqual(result.status, "中断")
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(list(workbook["采集结果"].values)[1:], [
                    ("监控设备采购公告", PUBLISHED, "甲站", "采购公告", LINK, "模型通过"),
                ])
                self.assertEqual(list(workbook["待复核"].values)[1:], [
                    ("监控维护采购公告", PUBLISHED, "甲站", "采购公告", review_link, "待复核", "模型请求超时"),
                ])
        self.assertTrue(any("甲站 · 景德镇 · 第 1 页" in message for message in messages if "已中断" in message))

    def test_interrupt_still_exports_if_the_source_fails_to_close(self) -> None:
        stop = Event()
        messages: list[str] = []

        def source() -> Generator[SourceEvent, None, None]:
            try:
                yield PageProgress("景德镇", 1, 2)
                yield Notice("监控设备采购公告", PUBLISHED, "采购公告", LINK)
                yield PageProgress("景德镇", 1, 2, finished=True)
                yield PageProgress("景德镇", 2, 2)
            finally:
                raise OSError("连接关闭失败")

        def report(message: str) -> None:
            messages.append(message)
            if message == "甲站 · 景德镇 · 第 2 页（最多 2 页）":
                stop.set()

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(PUBLISHED, PUBLISHED, 2, Path(directory), keywords=("监控",), model=None),
                sources=(CollectionSource("甲站", source),),
                report=report,
                stop=stop,
            )
            self.assertEqual(result.status, "中断")
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(workbook["采集结果"]["E2"].value, LINK)

        self.assertTrue(any("连接关闭失败" in message for message in messages))
