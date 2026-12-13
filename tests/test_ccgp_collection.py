import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector import ccgp
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import SiteError


SOURCE = "中国政府采购网"
DETAILS = "https://www.ccgp.gov.cn/cggg/dfgg"


def listing(
    link: str, title: str, published: str, category: str, region: str = "江西", *, summary: str = "景德镇，监控设备",
) -> str:
    return f"""
    <li>
        <a href="{link}">{title}</a>
        <p>{summary}</p>
        <span>{published} | 采购人：采购单位 | 代理机构：代理单位<br>
        <strong>{category}</strong> | <a href="javascript:void(0)">{region}</a> | <strong>货物类</strong></span>
    </li>
    """


def results(entries: list[str], total: int) -> str:
    return (
        f'<div><p>关键词：景德镇 全文检索 共找到 <span>{total}</span> 条内容</p></div>'
        f'<div class="vT-srch-result-list"><ul class="vT-srch-result-list-bid">{"".join(entries)}</ul></div>'
    )


class CcgpCollectionTests(unittest.TestCase):
    def test_desktop_source_uses_visible_chrome_and_keeps_results_on_http_failure(self) -> None:
        day = date(2026, 12, 8)
        first_page = results([
            listing(f"{DETAILS}/xjgg/t6.htm", "监控设备采购", "2026.12.08 09:00:00", "询价公告"),
        ], 42)
        messages: list[str] = []
        with (
            TemporaryDirectory() as directory,
            patch.object(ccgp, "browser_executable") as browser_executable,
            patch("playwright.sync_api.sync_playwright") as start_playwright,
            patch("procurement_collector.sources.urlopen", side_effect=AssertionError("Unexpected direct request")),
        ):
            chrome = Path(directory).resolve() / "chrome.exe"
            chrome.touch()
            browser_executable.return_value = chrome
            playwright = start_playwright.return_value.__enter__.return_value
            browser = playwright.chromium.launch.return_value
            page = browser.new_page.return_value
            successful_response = Mock(ok=True, status=200)
            failed_response = Mock(ok=False, status=429)
            page.goto.side_effect = [successful_response, failed_response]
            page.content.return_value = first_page

            result = run_collection(
                CollectionSettings(day, day, 5, Path(directory), keywords=("监控",), model=None),
                sources=(SOURCE_BUILDERS[SOURCE](day, day, 5),),
                report=messages.append,
            )

            playwright.chromium.launch.assert_called_once_with(
                executable_path=chrome, headless=False, timeout=ccgp.BROWSER_TIMEOUT_MS,
            )
            browser.new_page.assert_called_once_with()
            browser.close.assert_called_once_with()
            page.content.assert_called_once_with()
            requested_pages = [parse_qs(urlsplit(call.args[0]).query)["page_index"][0] for call in page.goto.call_args_list]
            self.assertEqual(requested_pages, ["1", "2"])
            self.assertEqual(result.row_count, 1)
            self.assertEqual(result.status, CollectionStatus.PARTIAL)
            self.assertTrue(any("HTTP 429" in message and "已完成 1 页" in message for message in messages))

    def test_desktop_source_reports_missing_chrome_before_launch(self) -> None:
        day = date(2026, 12, 8)
        with (
            TemporaryDirectory() as directory,
            patch.object(ccgp, "browser_executable", return_value=Path(directory) / "chrome.exe"),
            patch("playwright.sync_api.sync_playwright") as start_playwright,
        ):
            with self.assertRaisesRegex(SiteError, r"找不到 Chrome for Testing.*chrome\.exe"):
                list(SOURCE_BUILDERS[SOURCE](day, day, 1).read())
            start_playwright.assert_not_called()

    def test_collects_full_text_search_pages_and_exports_matching_titles(self) -> None:
        start, end = date(2026, 12, 7), date(2026, 12, 8)
        first = f"{DETAILS}/zbgg/t1.htm"
        second = f"{DETAILS}/gzgg/t2.htm"
        pages = {
            "1": results([
                listing(
                    first, "景德镇视频<span>监</span>控采购结果", "2026.12.08 23:59:59", "中标公告",
                    summary="景德镇，监控设备。软件提示为‘您的访问过于频繁’。",
                ),
                listing(f"{DETAILS}/qtgg/t3.htm", "景德镇办公家具采购", "2026.12.08 09:00:00", "其他公告"),
                listing(f"{DETAILS}/qtgg/t4.htm", "监控更新", "2026.12.06 23:59:59", "其他公告"),
            ], 42),
            "2": results([
                listing(second.removeprefix("https:"), "广东视频监控采购更正", "2026.12.07 00:00:00", "更正公告", "广东"),
                listing(f"{DETAILS}/qtgg/t5.htm", "监控采购意向", "2026.12.09 00:00:00", "采购意向"),
            ], 42),
        }
        requests: list[str] = []
        messages: list[str] = []

        def fetch(request: Request) -> str:
            self.assertEqual(request.get_method(), "GET")
            url = urlsplit(request.full_url)
            self.assertEqual((url.hostname, url.path), ("search.ccgp.gov.cn", "/bxsearch"))
            params = parse_qs(url.query, keep_blank_values=True)
            page = params.pop("page_index")[0]
            self.assertEqual(params, {
                "searchtype": ["2"], "bidSort": ["0"], "buyerName": [""], "projectId": [""],
                "pinMu": ["0"], "bidType": ["0"], "dbselect": ["bidx"], "kw": ["景德镇"],
                "start_time": ["2026:12:07"], "end_time": ["2026:12:08"], "timeType": ["6"],
                "displayZone": [""], "zoneId": [""], "pppStatus": ["0"], "agentName": [""],
            })
            requests.append(page)
            return pages[page]

        self.assertIs(SOURCE_BUILDERS[SOURCE], ccgp.source)
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(start, end, 2, Path(directory), keywords=("监控",), model=None),
                sources=(ccgp.source(start, end, 2, fetch=fetch),),
                report=messages.append,
            )
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values)[1:], [
                    ("景德镇视频监控采购结果", end, SOURCE, "中标公告", first, "仅初筛"),
                    ("广东视频监控采购更正", start, SOURCE, "更正公告", second, "仅初筛"),
                ])
                self.assertEqual(sheet["E2"].hyperlink.target, first)
                self.assertEqual(sheet["E3"].hyperlink.target, second)
            finally:
                workbook.close()

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(requests, ["1", "2"])
        self.assertIn(f"{SOURCE} · 景德镇（全文） · 第 2 页（最多 2 页）", messages)

    def test_stops_at_reported_last_page(self) -> None:
        day = date(2026, 12, 8)

        def fetch(request: Request) -> str:
            self.assertEqual(parse_qs(urlsplit(request.full_url).query)["page_index"], ["1"])
            return results([
                listing(f"{DETAILS}/xjgg/t6.htm", "无人机采购", "2026.12.08 09:00:00", "询价公告"),
            ], 1)

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(day, day, 5, Path(directory), keywords=("无人机",), model=None),
                sources=(ccgp.source(day, day, 5, fetch=fetch),),
                report=lambda _message: None,
            )

        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(result.row_count, 1)

    def test_reports_missing_search_results_when_the_site_reports_hits(self) -> None:
        day = date(2026, 12, 8)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(day, day, 1, Path(directory), model=None),
                sources=(ccgp.source(day, day, 1, fetch=lambda _request: results([], 42)),),
                report=messages.append,
            )

        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertTrue(any("搜索页报告有公告，但结果列表为空" in message for message in messages))

    def test_skips_malformed_detail_url_and_exports_later_announcement(self) -> None:
        day = date(2026, 12, 8)
        page = results([
            listing("https://[bad", "监控采购", "2026.12.08 10:00:00", "询价公告"),
            listing(f"{DETAILS}/xjgg/t8.htm", "监控设备采购", "2026.12.08 09:00:00", "询价公告"),
        ], 2)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(day, day, 1, Path(directory), keywords=("监控",), model=None),
                sources=(ccgp.source(day, day, 1, fetch=lambda _request: page),),
                report=messages.append,
            )

        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual(result.row_count, 1)
        self.assertTrue(any("已跳过一条公告 · 采购公告详情链接无效" in message for message in messages))

    def test_rate_limit_preserves_previous_page_and_reports_incomplete_source(self) -> None:
        day = date(2026, 12, 8)
        requests: list[str] = []
        messages: list[str] = []

        def fetch(request: Request) -> str:
            page = parse_qs(urlsplit(request.full_url).query)["page_index"][0]
            requests.append(page)
            if page == "1":
                return results([
                    listing(f"{DETAILS}/qtgg/t7.htm", "监控采购意向", "2026.12.08 09:00:00", "采购意向"),
                ], 42)
            return "<title>频繁访问!中国政府采购网</title><p>您的访问过于频繁,请稍后再试。</p>"

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(day, day, 5, Path(directory), keywords=("监控",), model=None),
                sources=(ccgp.source(day, day, 5, fetch=fetch),),
                report=messages.append,
            )

        self.assertEqual(requests, ["1", "2"])
        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual(result.row_count, 1)
        self.assertIn(
            f"{SOURCE} · 未完成 · 景德镇（全文） · 第 2 页 · 已完成 1 页 · 站点提示访问过于频繁，请稍后重试",
            messages,
        )
