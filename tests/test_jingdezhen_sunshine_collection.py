import os
import unittest
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from openpyxl import load_workbook

from procurement_collector import jingdezhen_sunshine
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import CollectionSource, Notice, SourceEvent
from procurement_collector.windows_uia import Element, ReadDocument


SEARCH = "https://www.jdzygcg.com/notice/search?page="
SOURCE = "景德镇阳光采购平台"
TODAY = date.today()


def card(identifier: int, day: date, category: str, title: str, *, has_link: bool = True) -> Element:
    return Element(class_name="project-card card-model", children=(
        Element(children=(
            Element(class_name="project-tag", children=(Element(name="公开招标"),)),
            Element(class_name="project-tag", children=(Element(name=category),)),
        )),
        Element(name=title, class_name="default-a content-type",
                value=f"/notice/{identifier}" if has_link else ""),
        Element(class_name="desc-wrapper", children=(
            Element(class_name="desc-item", children=(Element(name="发布日期: "), Element(name=day.isoformat()))),
        )),
    ))


class Browser:
    def __init__(self, *, total: int, pages: list[tuple[Element, ...]], descending: bool = False) -> None:
        self.total = total
        self.pages = pages
        self.descending = descending
        self.start_url = ""
        self.page = 0
        self.closed = False
        self.stalled = False
        self.updates_in_place = False

    @contextmanager
    def open(self, url: str) -> Iterator[ReadDocument]:
        self.start_url = url
        try:
            yield self.read
        finally:
            self.closed = True

    def next(self) -> None:
        if not self.stalled:
            self.page += 1

    def read(self) -> Element:
        url = self.start_url.replace("page=1", f"page={self.page + 1}")
        next_url = url.replace(f"page={self.page + 1}", f"page={self.page + 2}")
        last = self.page + 1 == len(self.pages)
        if self.updates_in_place:
            url, next_url = self.start_url, ""
        return Element(name="公告搜索", value=url, children=(
            Element(name=f"{self.total} 个相关结果"),
            Element(name="发布日期倒序" if self.descending else "", class_name="active"),
            *self.pages[self.page],
            Element(class_name="pager-box", children=(
                Element(name=str(self.page + 1), class_name="number active"),
                Element(name="下一页", class_name="btn btn-next disabled" if last else "btn btn-next",
                        value="" if last else next_url, invoke=None if last else self.next),
            )),
        ))


class JingdezhenSunshineCollectionTests(unittest.TestCase):
    def test_exports_date_boundaries_and_notice_types_within_page_limit(self) -> None:
        end, start = TODAY - timedelta(days=1), TODAY - timedelta(days=2)
        browser = Browser(total=12, pages=[
            (card(100, TODAY, "采购", "监控设备采购"), card(101, end, "采购", "视频监控设备采购")),
            (card(102, start, "变更", "监控设备更正公告"), card(103, start, "结果", "办公椅结果公示")),
            (card(104, start, "采购", "监控设备采购"),),
        ])
        messages: list[str] = []
        self.assertEqual(SOURCE_BUILDERS[SOURCE](start, end, 2).name, SOURCE)
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(start, end, 2, Path(directory), keywords=("监控",), model=None),
                sources=(jingdezhen_sunshine.source(start, end, 2, open_search=browser.open, report=messages.append),),
                report=messages.append,
            )
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                purchase = "https://www.jdzygcg.com/notice/101"
                correction = "https://www.jdzygcg.com/notice/102"
                self.assertEqual(list(sheet.values)[1:], [
                    ("视频监控设备采购", end, SOURCE, "采购公告", purchase, "仅初筛"),
                    ("监控设备更正公告", start, SOURCE, "变更公告", correction, "仅初筛"),
                ])
                self.assertEqual(sheet["E3"].hyperlink.target, correction)
            finally:
                workbook.close()
        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(browser.start_url, f"{SEARCH}1&releaseTime=30")
        self.assertEqual(browser.page, 1)
        self.assertTrue(browser.closed)
        self.assertTrue(any("达到页数上限" in message for message in messages), messages)

    def test_skips_bad_notice_and_reconciles_unique_notices_before_filters(self) -> None:
        shared = card(100, TODAY, "采购", "监控设备采购")
        browser = Browser(total=4, pages=[
            (shared, card(101, TODAY, "变更", "缺链接的更正", has_link=False)),
            (shared, card(102, TODAY, "候选", "监控系统候选人"), card(103, TODAY, "结果", "办公椅结果公示")),
        ])
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(TODAY, TODAY, 2, Path(directory), keywords=("监控",), model=None),
                sources=(jingdezhen_sunshine.source(TODAY, TODAY, 2, open_search=browser.open),),
                report=messages.append,
            )
            workbook = load_workbook(result.workbook)
            try:
                self.assertEqual(workbook["采集结果"]["D3"].value, "候选")
            finally:
                workbook.close()
        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual(result.row_count, 2)
        self.assertTrue(any("第 2 条公告缺少有效详情链接（缺链接的更正）" in m for m in messages), messages)
        self.assertTrue(any("去重后有 3 条有效公告，页面显示共 4 条" in m for m in messages), messages)

    def test_early_stop_requires_explicit_order_and_a_whole_page_in_order(self) -> None:
        day = TODAY - timedelta(days=35)
        in_range = card(100, day, "采购", "监控设备采购")
        older = card(101, day - timedelta(days=1), "变更", "监控设备更正公告")
        for descending, first, expected_page in (
            (True, (in_range, older), 0),
            (True, (older, in_range), 1),
            (False, (in_range, older), 1),
        ):
            with self.subTest(descending=descending, first=first):
                browser = Browser(total=3, pages=[first, (card(102, day, "采购", "监控主机采购"),)],
                                  descending=descending)
                messages: list[str] = []
                events = list(jingdezhen_sunshine.source(
                    day, day, 2, open_search=browser.open, report=messages.append,
                ).read())
                self.assertEqual(browser.page, expected_page)
                self.assertEqual(browser.start_url, f"{SEARCH}1")
                self.assertEqual(any("越过开始日期" in m for m in messages), expected_page == 0)
                self.assertEqual(sum(isinstance(event, Notice) for event in events), 2 + expected_page)

    def test_stalled_or_repeated_page_preserves_results_and_continues_to_next_source(self) -> None:
        first = (card(100, TODAY, "采购", "监控设备采购"),)

        def next_source() -> Generator[SourceEvent, None, None]:
            yield Notice("监控中心采购", TODAY, "采购公告", "https://example.com/notice/101")

        for stalled, reason in ((True, "等待目标页码 2 确认超时"), (False, "重复返回同一批公告")):
            with self.subTest(stalled=stalled), TemporaryDirectory() as directory:
                browser = Browser(total=2, pages=[first, first])
                browser.stalled = stalled
                messages: list[str] = []
                with patch.object(jingdezhen_sunshine, "WAIT_SECONDS", 0):
                    result = run_collection(
                        CollectionSettings(TODAY, TODAY, 2, Path(directory), keywords=("监控",), model=None),
                        sources=(
                            jingdezhen_sunshine.source(TODAY, TODAY, 2, open_search=browser.open),
                            CollectionSource("另一来源", next_source),
                        ),
                        report=messages.append,
                    )
                self.assertEqual(result.status, CollectionStatus.PARTIAL)
                self.assertEqual(result.row_count, 2)
                self.assertTrue(browser.closed)
                self.assertTrue(any("第 2 页 · 已完成 1 页 · " in m and reason in m for m in messages), messages)

    def test_invokes_next_button_when_pagination_keeps_the_same_url(self) -> None:
        browser = Browser(total=2, pages=[
            (card(100, TODAY, "采购", "监控设备采购"),),
            (card(101, TODAY, "变更", "监控设备更正"),),
        ])
        browser.updates_in_place = True
        messages: list[str] = []
        events = list(jingdezhen_sunshine.source(
            TODAY, TODAY, 2, open_search=browser.open, report=messages.append,
        ).read())
        self.assertEqual([notice.title for notice in events if isinstance(notice, Notice)],
                         ["监控设备采购", "监控设备更正"])
        self.assertTrue(any("已到末页 · 核对 2 条公告" in m for m in messages), messages)

    def test_different_malformed_pages_and_uia_errors_do_not_hide_later_notices(self) -> None:
        def missing_title(day: date) -> Element:
            return Element(class_name="project-card", children=(Element(name=day.isoformat()),))

        failed = Element(class_name="project-card", read_error="Windows UI Automation 读取失败（卡片已失效）")
        browser = Browser(total=4, pages=[
            (missing_title(TODAY),),
            (missing_title(TODAY - timedelta(days=1)), failed),
            (card(103, TODAY, "采购", "监控设备采购"),),
        ])
        messages: list[str] = []
        with TemporaryDirectory() as directory, patch.object(jingdezhen_sunshine, "WAIT_SECONDS", 0):
            result = run_collection(
                CollectionSettings(TODAY, TODAY, 3, Path(directory), keywords=("监控",), model=None),
                sources=(jingdezhen_sunshine.source(TODAY, TODAY, 3, open_search=browser.open),),
                report=messages.append,
            )
        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual(result.row_count, 1)
        self.assertEqual(sum("缺少标题" in m for m in messages), 2)
        self.assertTrue(any("第 2 条公告 · Windows UI Automation 读取失败" in m for m in messages), messages)

    def test_operator_can_retry_from_unfiltered_first_page_with_a_logged_reason(self) -> None:
        browser = Browser(total=0, pages=[()])
        messages: list[str] = []
        with patch.dict(os.environ, PROCUREMENT_SUNSHINE_UNFILTERED="现场比对发现日期范围内的遗漏"):
            list(jingdezhen_sunshine.source(
                TODAY - timedelta(days=29), TODAY, 1, open_search=browser.open, report=messages.append,
            ).read())
        self.assertEqual(browser.start_url, f"{SEARCH}1")
        self.assertTrue(any("从未限定发布时间的第 1 页采集 · 现场比对发现日期范围内的遗漏" in m
                            for m in messages), messages)

    def test_interrupt_closes_window_and_exports_accumulated_notices(self) -> None:
        stop = Event()
        first = (card(100, TODAY, "采购", "监控设备采购"),)
        browser = Browser(total=2, pages=[first, first])
        browser.stalled = True

        def report(message: str) -> None:
            if "第 2 页" in message:
                stop.set()

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(TODAY, TODAY, 2, Path(directory), keywords=("监控",), model=None),
                sources=(jingdezhen_sunshine.source(TODAY, TODAY, 2, open_search=browser.open, stop=stop),),
                report=report,
                stop=stop,
            )
        self.assertEqual(result.status, CollectionStatus.INTERRUPTED)
        self.assertEqual(result.row_count, 1)
        self.assertTrue(browser.closed)
