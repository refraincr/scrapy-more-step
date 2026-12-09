import os
import unittest
from collections.abc import Generator
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from openpyxl import load_workbook
from playwright.sync_api import Route, sync_playwright

from procurement_collector import jingdezhen_sunshine
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import CollectionSource, Notice, SourceEvent


SEARCH = "https://www.jdzygcg.com/notice/search?page="
SOURCE = "景德镇阳光采购平台"


def card(identifier: int, day: int, category: str, title: str) -> str:
    return f"""
    <div>
      <div><span>公开招标</span><span>{category}</span><a href="/notice/{identifier}">{title}</a></div>
      <div><span>地区: 江西省-景德镇市</span><span>发布日期: <span>2026-12-{day:02}</span></span></div>
    </div>
    """


class JingdezhenSunshineCollectionTests(unittest.TestCase):
    def test_exports_date_boundaries_and_notice_types_within_page_limit(self) -> None:
        pages = {
            f"{SEARCH}1": "12 个相关结果" + card(100, 9, "采购", "监控设备采购") + card(101, 8, "采购", "<strong>视频</strong>监控设备采购"),
            f"{SEARCH}2": "12 个相关结果" + card(102, 7, "变更", "监控设备更正公告") + card(103, 7, "结果", "办公椅结果公示"),
        }
        requests: list[str] = []

        def load(url: str) -> str:
            requests.append(url)
            return pages[url]

        start, end = date(2026, 12, 7), date(2026, 12, 8)
        self.assertEqual(SOURCE_BUILDERS[SOURCE](start, end, 2).name, SOURCE)
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(start, end, 2, Path(directory), keywords=("监控",), model=None),
                sources=(jingdezhen_sunshine.source(start, end, 2, open_search=lambda: nullcontext(load)),),
                report=lambda _message: None,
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
        self.assertEqual(requests, [f"{SEARCH}1", f"{SEARCH}2"])

    def test_early_stop_respects_notice_order(self) -> None:
        day = date(2026, 12, 7)
        sorted_page = card(100, 7, "采购", "监控设备采购") + card(101, 6, "变更", "监控设备更正公告")
        unsorted_page = card(101, 6, "变更", "监控设备更正公告") + card(100, 7, "采购", "监控设备采购")
        for first_page, expected_pages, expected_count in ((sorted_page, 1, 1), (unsorted_page, 2, 2)):
            with self.subTest(expected_pages=expected_pages), TemporaryDirectory() as directory:
                pages = {
                    f"{SEARCH}1": first_page,
                    f"{SEARCH}2": card(102, 7, "结果", "监控设备结果公示"),
                }
                requests: list[str] = []

                def load(url: str) -> str:
                    requests.append(url)
                    return pages[url]

                result = run_collection(
                    CollectionSettings(day, day, 2, Path(directory), keywords=("监控",), model=None),
                    sources=(jingdezhen_sunshine.source(day, day, 2, open_search=lambda: nullcontext(load)),),
                    report=lambda _message: None,
                )
                self.assertEqual(result.status, CollectionStatus.COMPLETE)
                self.assertEqual(result.row_count, expected_count)
                self.assertEqual(requests, [f"{SEARCH}{number}" for number in range(1, expected_pages + 1)])

    def test_overlapping_pages_keep_reading_and_export_the_displayed_notice_type(self) -> None:
        day = date(2026, 12, 7)
        shared = card(101, 7, "采购", "监控设备采购")
        pages = {
            f"{SEARCH}1": "4 个相关结果" + card(100, 7, "采购", "视频监控采购") + shared,
            f"{SEARCH}2": "4 个相关结果" + shared + card(102, 7, "变更", "监控系统更正公告"),
            f"{SEARCH}3": "4 个相关结果" + card(103, 7, "采购意向", "监控平台采购意向"),
        }
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(day, day, 3, Path(directory), keywords=("监控",), model=None),
                sources=(jingdezhen_sunshine.source(day, day, 3, open_search=lambda: nullcontext(pages.__getitem__)),),
                report=lambda _message: None,
            )
            workbook = load_workbook(result.workbook)
            try:
                self.assertEqual(workbook["采集结果"]["D5"].value, "采购意向")
            finally:
                workbook.close()
        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(result.row_count, 4)

    def test_unreadable_page_preserves_results_and_continues_to_next_source(self) -> None:
        day = date(2026, 12, 7)
        messages: list[str] = []

        def load(url: str) -> str:
            if url == f"{SEARCH}1":
                return card(100, 7, "采购", "监控设备采购")
            return "<html><title>405</title><body>访问被阻断</body></html>"

        def next_source() -> Generator[SourceEvent, None, None]:
            yield Notice("监控中心采购", day, "采购公告", "https://example.com/notice/101")

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(day, day, 2, Path(directory), keywords=("监控",), model=None),
                sources=(
                    jingdezhen_sunshine.source(day, day, 2, open_search=lambda: nullcontext(load)),
                    CollectionSource("另一来源", next_source),
                ),
                report=messages.append,
            )
        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual(result.row_count, 2)
        self.assertIn(
            f"{SOURCE} · 未完成 · 公告搜索 · 第 2 页 · 已完成 1 页 · 未能识别公告搜索结果中的详情链接。",
            messages,
        )


EDGE = (
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    / "Microsoft/Edge/Application/msedge.exe"
)


@unittest.skipUnless(os.name == "nt" and EDGE.is_file(), "此测试需要 Windows 上已安装的 Microsoft Edge")
class VisibleBrowserTests(unittest.TestCase):
    def test_operator_can_continue_and_either_finish_on_an_empty_page_or_cancel(self) -> None:
        blocked_page = """
        <button onclick="document.body.replaceChildren(document.querySelector('template').content)">继续</button>
        <template>
        """ + card(100, 7, "采购", "监控设备采购") + "</template>"
        day = date(2026, 12, 7)
        for cancel in (False, True):
            with self.subTest(cancel=cancel), TemporaryDirectory() as directory, sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=False)
                try:
                    page = browser.new_page()

                    def serve(route: Route) -> None:
                        if route.request.url == f"{SEARCH}1" or (cancel and route.request.url == f"{SEARCH}2"):
                            route.fulfill(body=blocked_page, content_type="text/html; charset=UTF-8")
                        elif route.request.url == f"{SEARCH}2":
                            route.fulfill(body="0 个相关结果", content_type="text/html; charset=UTF-8")
                        else:
                            route.abort()

                    page.route("**/*", serve)
                    stop = Event()
                    messages: list[str] = []

                    def report(message: str) -> None:
                        messages.append(message)
                        if "等待公告列表" in message:
                            if page.url == f"{SEARCH}1":
                                page.get_by_role("button", name="继续").click(timeout=1000)
                            else:
                                stop.set()

                    browser_factory = Mock()
                    launch = browser_factory.chromium.launch
                    launch.return_value = Mock(wraps=browser)
                    launch.return_value.new_page.return_value = page
                    with patch.object(jingdezhen_sunshine, "sync_playwright", return_value=nullcontext(browser_factory)):
                        result = run_collection(
                            CollectionSettings(day, day, 2, Path(directory), keywords=("监控",), model=None),
                            sources=(jingdezhen_sunshine.source(day, day, 2, stop=stop, report=report),),
                            stop=stop,
                            report=report,
                        )
                    launch.assert_called_once_with(channel="msedge", headless=False)
                    expected = CollectionStatus.INTERRUPTED if cancel else CollectionStatus.COMPLETE
                    self.assertEqual(result.status, expected, messages)
                    self.assertEqual(result.row_count, 1)
                    workbook = load_workbook(result.workbook)
                    try:
                        self.assertEqual(workbook["采集结果"]["A2"].value, "监控设备采购")
                    finally:
                        workbook.close()
                finally:
                    browser.close()
