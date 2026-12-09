import os
import unittest
from collections.abc import Generator, Iterator
from contextlib import contextmanager, nullcontext
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch

from openpyxl import load_workbook

from procurement_collector import jingdezhen_sunshine as sunshine
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.sources import CollectionSource, Notice, SourceEvent
from procurement_collector.sunshine_uia import ReaderReply, ReaderRow, Request, browser_executable, open_reader


DAY = date(2026, 12, 7)


def row(identifier: int, day: int, label: str = "采购", title: str = "视频监控设备采购") -> ReaderRow:
    return {
        "url": f"/notice/{identifier}", "title": title, "day": f"2026-12-{day:02}",
        "category": label, "identity": str(identifier), "error": "",
    }


class SunshineSearchTests(unittest.TestCase):
    def test_recent_range_includes_today_and_the_preceding_29_days(self) -> None:
        today = date(2026, 12, 9)
        for days, expected, fallback in (
            (29, "&releaseTime=30", ""), (30, "", ""), (29, "", "验收发现指定日期内有遗漏"),
        ):
            with (
                self.subTest(days=days, fallback=fallback),
                patch.object(sunshine, "date", wraps=date) as clock,
                patch.dict(os.environ, PROCUREMENT_SUNSHINE_UNFILTERED=fallback),
            ):
                clock.today.return_value = today
                opened: list[str] = []
                messages: list[str] = []

                def open_search(url: str) -> nullcontext[Request]:
                    opened.append(url)
                    return nullcontext(lambda _command: {"total": 0, "last": True, "rows": []})

                list(sunshine.source(today - timedelta(days=days), today, 1,
                                     open_search=open_search, report=messages.append).read())
                self.assertEqual(opened, [f"{sunshine.SEARCH}?page=1{expected}"])
                if fallback:
                    self.assertTrue(any(fallback in message for message in messages))

    def test_exports_date_boundaries_and_notice_types_within_page_limit(self) -> None:
        pages: dict[str, ReaderReply] = {
            "read 1": {"total": 12, "rows": [row(100, 9), row(101, 8)]},
            "next 2": {},
            "read 2": {"total": 12, "rows": [
                row(102, 7, "变更", "监控设备更正公告"), row(103, 7, "结果", "办公椅结果公示"),
            ]},
        }
        commands: list[str] = []

        def request(command: str) -> ReaderReply:
            commands.append(command)
            return pages[command]

        start, end = DAY, date(2026, 12, 8)
        self.assertEqual(SOURCE_BUILDERS[sunshine.SOURCE](start, end, 2).name, sunshine.SOURCE)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(start, end, 2, Path(directory), keywords=("监控",), model=None),
                sources=(sunshine.source(start, end, 2, open_search=lambda _url: nullcontext(request),
                                         report=messages.append),),
                report=messages.append,
            )
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                purchase = "https://www.jdzygcg.com/notice/101"
                correction = "https://www.jdzygcg.com/notice/102"
                self.assertEqual(list(sheet.values)[1:], [
                    ("视频监控设备采购", end, sunshine.SOURCE, "采购公告", purchase, "仅初筛"),
                    ("监控设备更正公告", start, sunshine.SOURCE, "变更公告", correction, "仅初筛"),
                ])
                self.assertEqual(sheet["E3"].hyperlink.target, correction)
            finally:
                workbook.close()
        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(commands, ["read 1", "next 2", "read 2"])
        self.assertIn(f"{sunshine.SOURCE} · 达到页数上限（2 页）", messages)

    def test_early_stop_requires_confirmed_order_and_checks_the_entire_page(self) -> None:
        older = row(101, 6, "变更")
        current = row(100, 7)
        for ordered, first_page, expected in (
            (True, [current, older], 1), (True, [older, current], 2), (False, [current, older], 2),
        ):
            with self.subTest(ordered=ordered, first_page=first_page), TemporaryDirectory() as directory:
                pages: dict[str, ReaderReply] = {
                    "read 1": {"rows": first_page, "descending": ordered},
                    "next 2": {},
                    "read 2": {"rows": [row(102, 7, "结果")]},
                }
                messages: list[str] = []
                result = run_collection(
                    CollectionSettings(DAY, DAY, 2, Path(directory), keywords=("监控",), model=None),
                    sources=(sunshine.source(DAY, DAY, 2, open_search=lambda _url: nullcontext(pages.__getitem__),
                                             report=messages.append),),
                    report=messages.append,
                )
                self.assertEqual(result.status, CollectionStatus.COMPLETE)
                self.assertEqual(result.row_count, expected)
                self.assertEqual(any("已越过开始日期" in message for message in messages), expected == 1)

    def test_last_page_counts_unique_valid_links_before_date_and_keyword_filters(self) -> None:
        shared = row(101, 7, "采购意向")
        shared["url"] = "https://jdzygcg.com/notice/101?source=search"
        pages: dict[str, ReaderReply] = {
            "read 1": {"total": 4, "rows": [row(100, 8), shared]},
            "next 2": {},
            "read 2": {"total": 4, "rows": [
                row(101, 7, "采购意向"), row(102, 7, "结果", "椅子结果公示"), row(103, 7),
            ], "last": True},
        }
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(DAY, DAY, 2, Path(directory), keywords=("监控",), model=None),
                sources=(sunshine.source(DAY, DAY, 2, open_search=lambda _url: nullcontext(pages.__getitem__),
                                         report=lambda _message: None),),
                report=lambda _message: None,
            )
            workbook = load_workbook(result.workbook)
            try:
                self.assertEqual(workbook["采集结果"]["D2"].value, "采购意向")
                self.assertEqual(workbook["采集结果"]["E2"].hyperlink.target, shared["url"])
            finally:
                workbook.close()
        self.assertEqual(result.status, CollectionStatus.COMPLETE)
        self.assertEqual(result.row_count, 2)

    def test_missing_type_preserves_usable_rows_and_marks_total_mismatch(self) -> None:
        messages: list[str] = []
        page: ReaderReply = {"total": 2, "rows": [row(100, 7, ""), row(101, 7)], "last": True}
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(DAY, DAY, 1, Path(directory), keywords=("监控",), model=None),
                sources=(sunshine.source(DAY, DAY, 1, open_search=lambda _url: nullcontext(lambda _command: page)),),
                report=messages.append,
            )
        self.assertEqual(result.status, CollectionStatus.PARTIAL)
        self.assertEqual(result.row_count, 1)
        self.assertTrue(any("第 1 条公告（视频监控设备采购）缺少公告类型" in line for line in messages))
        self.assertTrue(any("已完成 1 页 · 已到末页，去重后有 1 条有效公告，页面显示共 2 条" in line for line in messages))

    def test_unreadable_or_repeated_page_preserves_results_and_continues_to_next_source(self) -> None:
        def next_source() -> Generator[SourceEvent, None, None]:
            yield Notice("监控中心采购", DAY, "采购公告", "https://example.com/notice/101")

        first: ReaderReply = {"rows": [row(100, 7)]}
        blocked: ReaderReply = {"waiting": "站点提示 HTTP ERROR 405"}
        for reply, reason in ((blocked, "HTTP ERROR 405"),
                              (first, "翻页后重复返回同一批公告")):
            with (
                self.subTest(reason=reason),
                TemporaryDirectory() as directory,
                patch.object(sunshine, "WAIT_SECONDS", 0),
            ):
                messages: list[str] = []
                pages: dict[str, ReaderReply] = {"read 1": first, "next 2": {}, "read 2": reply}
                result = run_collection(
                    CollectionSettings(DAY, DAY, 2, Path(directory), keywords=("监控",), model=None),
                    sources=(
                        sunshine.source(DAY, DAY, 2, open_search=lambda _url: nullcontext(pages.__getitem__)),
                        CollectionSource("另一来源", next_source),
                    ),
                    report=messages.append,
                )
                self.assertEqual(result.status, CollectionStatus.PARTIAL)
                self.assertEqual(result.row_count, 2)
                self.assertTrue(any(f"第 2 页 · 已完成 1 页 · 等待第 2 页超时" in line and reason in line
                                    for line in messages))

    def test_interrupt_closes_reader_and_keeps_completed_page_results(self) -> None:
        closed = Event()
        stop = Event()

        def request(command: str) -> ReaderReply:
            if command == "read 1":
                return {"rows": [row(100, 7)]}
            if command == "read 2":
                stop.set()
            return {}

        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            try:
                yield request
            finally:
                closed.set()

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(DAY, DAY, 2, Path(directory), keywords=("监控",), model=None),
                sources=(sunshine.source(DAY, DAY, 2, stop=stop, open_search=open_search),),
                report=lambda _message: None, stop=stop,
            )
        self.assertTrue(closed.is_set())
        self.assertEqual(result.status, CollectionStatus.INTERRUPTED)
        self.assertEqual(result.row_count, 1)


@unittest.skipUnless(os.name == "nt" and browser_executable().is_file(), "需要 Windows 桌面和 Chrome for Testing")
class VisibleChromeTests(unittest.TestCase):
    def test_reads_and_pages_through_visible_chrome(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                second = self.path == "/notice/search?page=2"
                identifier, day = (102, 7) if second else (101, 8)
                pager = "" if second else '<a class="btn-next" href="?page=2">下一页</a>'
                category = "变更" if second else "采购"
                card_attributes = "" if second else 'role="group" class="project-card"'
                html = f"""<!doctype html><meta charset="utf-8"><title>公告搜索 · 景德镇市阳光采购平台</title>
                <p>2 个相关结果</p>
                <button class="active">发布日期倒序</button>
                <div {card_attributes}>
                  <div><span role="group" class="project-tag">公开招标</span> <span role="group" class="project-tag">{category}</span>
                    <a class="content-type" href="/notice/{identifier}"><strong>视频</strong>监控设备采购</a>
                  </div>
                  <div><span role="group" class="desc-item">发布日期: <span>2026-12-{day:02}</span></span></div>
                </div>{pager}"""
                data = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:
                pass

        def read(request: Request, number: int) -> ReaderReply:
            deadline = monotonic() + 25
            reply: ReaderReply = {}
            while monotonic() < deadline:
                reply = request(f"read {number}")
                if "rows" in reply:
                    return reply
                stop.wait(0.25)
            self.fail(f"第 {number} 页未加载：{reply}")

        stop = Event()
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with open_reader(f"http://127.0.0.1:{server.server_port}/notice/search?page=1", stop=stop) as request:
                    first = read(request, 1)
                    self.assertEqual(first["total"], 2)
                    self.assertTrue(first["descending"])
                    self.assertFalse(first["last"])
                    self.assertEqual(first["rows"][0]["category"], "采购")
                    self.assertEqual(first["rows"][0]["day"], "2026-12-08")
                    self.assertEqual(first["rows"][0]["title"], "视频监控设备采购")
                    self.assertTrue(first["rows"][0]["url"].endswith("/notice/101"))
                    request("next 2")
                    second = read(request, 2)
                    self.assertTrue(second["last"])
                    self.assertEqual(second["rows"][0]["category"], "变更")
                    self.assertTrue(second["rows"][0]["url"].endswith("/notice/102"))
            finally:
                server.shutdown()
                worker.join()
