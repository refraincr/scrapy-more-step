import json
import sys
import unittest
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch
from urllib.request import Request as ModelRequest

from openpyxl import load_workbook

from procurement_collector import jiangxi_procurement
from procurement_collector.__main__ import SOURCE_BUILDERS
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.model import ModelSettings
from procurement_collector.sources import CollectionSource, Notice, SiteError, SourceEvent
from procurement_collector.sunshine_uia import ReaderReply, ReaderRow, Request, browser_executable, open_reader


BASE = "https://zfcg.jxf.gov.cn/maincms-web/articleJx?type=article&id="
FIRST = BASE + "836661f4-9ba9-4bc2-917d-8b3cc87f3732"
SECOND = BASE + "cdc055c3-f0e0-4ed0-b20b-27488880ef94"
START = date(2026, 12, 1)
END = date(2026, 12, 9)
INTENT = "某单位12月政府采购意向公告"


def row(title: str, *, day: str = "2026-12-09", category: str = "", url: str = "") -> ReaderRow:
    return {"title": title, "day": day, "category": category, "url": url, "identity": title, "error": ""}


class JiangxiProcurementTests(unittest.TestCase):
    def test_source_can_be_selected_independently(self) -> None:
        self.assertEqual(SOURCE_BUILDERS["江西省政府采购网"](START, END, 2).name, "江西省政府采购网")

    def test_intent_projects_and_list_titles_export_one_row_per_notice(self) -> None:
        @contextmanager
        def open_search(url: str) -> Iterator[Request]:
            self.assertEqual(url, "https://zfcg.jxf.gov.cn/maincms-web/fullSearchingJx")
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [
                    row(INTENT, url=FIRST),
                    row("机房改造政府采购意向公告"),
                    row("机房改造旧公告", day="2026-11-30", category="采购公告", url=SECOND),
                    row("某单位十二月采购计划", category="采购意向"),
                ], "last": False},
                "open 1": {},
                "return": {},
                "open 2": {},
                "next 2": {},
                "read 2": {"rows": [
                    row(INTENT, url=FIRST),
                    row("机房升级", day="2026-12-01", category="采购公告", url=SECOND),
                ], "last": False},
            }
            position = ""

            def request(command: str) -> ReaderReply:
                nonlocal position
                if command.startswith("open "):
                    position = command
                if command == "detail projects":
                    projects = ["办公桌椅", "机房改造"] if position == "open 1" else ["办公桌椅"]
                    return {"url": FIRST if position == "open 1" else "", "projects": projects}
                return replies[command]

            yield request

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

    def test_missing_export_fields_leave_cells_blank_without_failing_the_source(self) -> None:
        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [
                    row("机房改造，类型待定", url=FIRST),
                    row("另一个机房改造公告"),
                    row("机房升级采购计划", category="采购意向"),
                    row(INTENT, category="变更公告", url=SECOND),
                ], "last": True},
                "open 2": {},
                "open 3": {},
                "open 4": {},
                "return": {},
            }
            position = ""

            def request(command: str) -> ReaderReply:
                nonlocal position
                if command.startswith("open "):
                    position = command
                if command in ("detail", "detail projects"):
                    if position == "open 4":
                        return {"url": FIRST, "projects": ["机房改造"]}
                    return {"waiting": "站点尚未显示详情"}
                return replies[command]

            yield request

        logs: list[str] = []
        with TemporaryDirectory() as directory, patch.object(jiangxi_procurement, "WAIT_SECONDS", 0):
            settings = CollectionSettings(START, END, 1, Path(directory), keywords=("机房",), model=None)
            result = run_collection(settings, report=logs.append, sources=[
                jiangxi_procurement.source(START, END, 1, open_search=open_search),
            ])
            self.assertEqual(result.status, CollectionStatus.COMPLETE)
            self.assertEqual(result.row_count, 4)
            self.assertFalse(any("无法确认公告类型" in log for log in logs))
            self.assertTrue(any(
                "另一个机房改造公告" in log and "无法取得详情链接" in log and "站点尚未显示详情" in log
                for log in logs
            ))
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertIsNone(sheet["D2"].value)
                self.assertIsNone(sheet["D3"].value)
                for coordinate in ("E3", "E4"):
                    self.assertIsNone(sheet[coordinate].value)
                    self.assertIsNone(sheet[coordinate].hyperlink)
                self.assertEqual(sheet["D4"].value, "采购意向")
                self.assertEqual(sheet["D5"].value, "变更公告")
                self.assertEqual(sheet["E5"].value, SECOND)
            finally:
                workbook.close()

    def test_missing_intent_details_skip_rows_and_preserve_remaining_results(self) -> None:
        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [
                    row("无法打开的采购意向", url=FIRST),
                    row("没有项目名称的采购意向", url=SECOND),
                    row("机房升级", category="采购公告", url=FIRST),
                ], "last": True},
                "open 2": {},
                "detail projects": {"url": SECOND, "projects": ["  "]},
                "return": {},
            }

            def request(command: str) -> ReaderReply:
                if command == "open 1":
                    raise SiteError("公告行没有可调用的详情入口。")
                return replies[command]

            yield request

        logs: list[str] = []
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(START, END, 1, Path(directory), keywords=("机房",), model=None)
            result = run_collection(settings, report=logs.append, sources=[
                jiangxi_procurement.source(START, END, 1, open_search=open_search),
            ])
            self.assertEqual(result.status, CollectionStatus.PARTIAL)
            self.assertEqual(result.row_count, 1)
        self.assertTrue(any("无法打开的采购意向" in log and "没有可调用的详情入口" in log for log in logs))
        self.assertTrue(any("没有项目名称的采购意向" in log and "未读到采购项目名称" in log for log in logs))

    def test_projects_are_screened_individually_and_approval_resolves_model_failure(self) -> None:
        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [row(INTENT, url=FIRST)], "last": True},
                "open 1": {},
                "detail projects": {"url": FIRST, "projects": ["办公桌椅", "机房家具", "监控平台维护", "机房改造"]},
                "return": {},
            }
            yield replies.__getitem__

        submitted: list[str] = []

        def respond(request: ModelRequest, _timeout: float) -> bytes:
            assert isinstance(request.data, bytes)
            messages = json.loads(request.data)["messages"]
            project: str = json.loads(messages[1]["content"])["title"]
            submitted.append(project)
            if project == "监控平台维护":
                return b'{"choices":[]}'
            decision = "通过" if project == "机房改造" else "拒绝"
            return json.dumps({"choices": [{"message": {"content": decision}}]}).encode()

        with TemporaryDirectory() as directory:
            settings = CollectionSettings(
                START, END, 1, Path(directory), keywords=("办公", "机房", "监控"), excluded_phrases=("机房家具",),
                model=ModelSettings(api_key="test-key"),
            )
            result = run_collection(settings, report=lambda _: None, send_model_request=respond, sources=[
                jiangxi_procurement.source(START, END, 1, open_search=open_search),
            ])
            self.assertEqual(result.row_count, 1)
            workbook = load_workbook(result.workbook)
            try:
                self.assertEqual(workbook["采集结果"]["A2"].value, INTENT)
                self.assertEqual(workbook["待复核"].max_row, 1)
            finally:
                workbook.close()
        self.assertEqual(submitted, ["办公桌椅", "监控平台维护", "机房改造"])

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

    def test_keeps_resolved_details_and_list_links_when_return_to_list_fails(self) -> None:
        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [
                    row(INTENT),
                    row("机房升级采购公告", category="采购公告", url=SECOND),
                    row("另一条机房改造采购公告", category="采购公告"),
                ], "last": False},
                "open 1": {},
                "detail projects": {"url": FIRST, "projects": ["机房改造"]},
                "return": {"waiting": "列表标签页未恢复"},
            }
            yield replies.__getitem__

        logs: list[str] = []
        with TemporaryDirectory() as directory, patch.object(jiangxi_procurement, "WAIT_SECONDS", 0):
            settings = CollectionSettings(START, END, 2, Path(directory), keywords=("机房",), model=None)
            result = run_collection(settings, report=logs.append, sources=[
                jiangxi_procurement.source(START, END, 2, open_search=open_search),
            ])
            self.assertEqual(result.status, CollectionStatus.PARTIAL)
            self.assertTrue(any("列表标签页未恢复" in log and "已完成 0 页" in log for log in logs))
            workbook = load_workbook(result.workbook)
            try:
                self.assertEqual(result.row_count, 3)
                sheet = workbook["采集结果"]
                self.assertEqual(sheet["E2"].value, FIRST)
                self.assertEqual(sheet["E3"].value, SECOND)
                self.assertIsNone(sheet["E4"].value)
            finally:
                workbook.close()

    def test_read_without_keyword_screening_also_reads_intent_projects(self) -> None:
        @contextmanager
        def open_search(_url: str) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                "search 2026-12-01 2026-12-09": {},
                "read 1": {"rows": [
                    row(INTENT),
                    row("机房升级", category="采购公告", url=SECOND),
                    row("另一份采购公告", category="采购公告"),
                ], "last": True},
                "open 1": {},
                "detail projects": {"url": FIRST, "projects": ["机房改造"]},
                "return": {},
            }
            yield replies.__getitem__

        events = list(jiangxi_procurement.source(START, END, 1, open_search=open_search).read())
        self.assertEqual(
            [(event.link, event.project_names) for event in events if isinstance(event, Notice)],
            [(FIRST, ("机房改造",)), (SECOND, ())],
        )
        self.assertEqual([str(event) for event in events if isinstance(event, SiteError)], [
            "第 3 条公告（另一份采购公告） · 列表缺少详情链接。",
        ])


@unittest.skipUnless(sys.platform == "win32" and browser_executable().is_file(), "需要 Windows 和 Chrome for Testing")
class JiangxiProcurementBrowserTests(unittest.TestCase):
    def test_jump_waits_for_new_rows_and_next_page_uses_the_confirmed_page(self) -> None:
        html = """<!doctype html><meta charset="utf-8"><title>江西公告跳页验收</title>
<input placeholder="请选择区划" value="景德镇市">
<input class="el-range-input" placeholder="开始日期" value="2026-12-01 00:00:00">
<input class="el-range-input" placeholder="结束日期" value="2026-12-09 23:59:59">
<button class="megaloscope" onclick="cutoff.textContent = '2026-12-09'; setTimeout(() => paint('同名公告', '1'), 1200)">搜索</button>
<div class="conditionwrap_list"><span>共为您找到</span> <span>5880</span>
    <span>条内容，查询日期到</span> <span id="cutoff">2026-12-08</span></div>
<ul class="contentListUl" id="results"></ul>
<div class="el-pagination">
  <ul class="el-pager"><li class="number active" id="active">1</li><li class="number">588</li></ul>
  <button class="btn-next" id="nextPage" onclick="paginate(588)">下一页</button>
  <span class="el-pagination__jump">前往
    <span class="el-pagination__editor"><input type="number" min="1" max="588" value="1"
        onchange="paginate(Number(this.value))"></span>页
  </span>
</div>
<script>
function paint(title, id, day = '2026-12-09') {
    results.innerHTML = '<li><a href="/maincms-web/articleJx?id=' + id + '">' + title +
        '</a> <span>' + day + ' 12:00:00</span></li>';
}
function paginate(page) {
    active.textContent = page;
    nextPage.disabled = page === 588;
    setTimeout(() => paint('同名公告', page), 1000);
}
paint('查询前公告', '0', '2026-12-08');
</script>"""

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html.encode("utf-8"))

            def log_message(self, format: str, *args: object) -> None:
                pass

        stop = Event()
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            try:
                with open_reader(f"{origin}/maincms-web/fullSearchingJx", stop=stop) as request:
                    def read(command: str) -> ReaderReply:
                        deadline = monotonic() + 12
                        reply: ReaderReply = {}
                        while monotonic() < deadline:
                            reply = request(command)
                            if "waiting" not in reply:
                                return reply
                            stop.wait(0.15)
                        self.fail(f"{command} 超时：{reply}")

                    read("search 2026-12-01 2026-12-09")
                    self.assertEqual(read("read 1")["rows"][0]["url"], f"{origin}/maincms-web/articleJx?id=1")
                    read("jump 587")
                    self.assertIn("waiting", request("read 587"))
                    self.assertEqual(read("read 587")["rows"][0]["url"], f"{origin}/maincms-web/articleJx?id=587")
                    read("next 588")
                    last = read("read 588")
                    self.assertEqual(last["rows"][0]["url"], f"{origin}/maincms-web/articleJx?id=588")
                    self.assertTrue(last["last"])
            finally:
                server.shutdown()
                thread.join()

    def test_confirms_result_date_and_detail_title_in_the_visible_browser(self) -> None:
        search = f"""<!doctype html><meta charset="utf-8"><title>江西公告验收页面</title>
<input placeholder="请选择区划" value="景德镇市">
<input class="el-range-input" placeholder="开始日期" value="2026-12-01 00:00:00">
<input class="el-range-input" placeholder="结束日期" value="2026-12-09 23:59:59">
<button class="megaloscope" onclick="setTimeout(() => cutoff.textContent = '2026-12-09', 850)">搜索</button>
<div class="conditionwrap_list"><span>共为您找到</span> <span>3</span>
    <span>条内容，查询日期到</span> <span id="cutoff">2026-12-08</span></div>
<ul class="contentListUl">
    <li><div><a href="/maincms-web/articleJx?type=article&amp;id=deadbeef">机房升级</a>
        <span>2026-12-09 12:00:00</span></div><div>公告类型：采购公告</div></li>
    <li><div><a href="/maincms-web/articleJx?type=article&amp;id=abc123" target="_blank">{INTENT}</a>
        <span>2026-12-09 11:00:00</span></div></li>
    <li onclick="location.href='/preview'"><div><span>{INTENT}（预览）</span>
        <span>2026-12-09 10:00:00</span></div></li>
</ul>
<ul><li class="number active">1</li></ul><button class="btn-next" disabled>下一页</button>
"""
        detail = f"""<!doctype html><meta charset="utf-8"><title>公告详情</title>
<h1 class="articleTitle">另一条公告</h1>
<div class="articleMsg" role="group">
    <p>现将本单位的政府采购意向公开如下：</p>
    <table class="noticeTable" id="projects" hidden><tr><th>序号</th><th>采购项目名称</th><th>采购需求概况</th></tr>
        <tr><td>1</td><td>办公桌椅</td><td>办公家具配置</td></tr>
        <tr><td>2</td><td>机房改造</td><td>网络设备升级</td></tr></table>
</div>
<script>
setTimeout(() => document.querySelector('.articleTitle').textContent = '{INTENT}', 2500);
setTimeout(() => document.querySelector('#projects').hidden = false, 3900);
</script>
"""

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                html = detail if self.path.startswith("/maincms-web/articleJx?") else search
                if self.path == "/preview":
                    html = detail.split("<script>")[0].replace("另一条公告", f"{INTENT}（预览）").replace(" hidden", "")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html.encode("utf-8"))

            def log_message(self, format: str, *args: object) -> None:
                pass

        stop = Event()
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            try:
                with open_reader(f"{origin}/maincms-web/fullSearchingJx", stop=stop) as request:
                    request("search 2026-12-01 2026-12-09")
                    deadline = monotonic() + 12
                    while monotonic() < deadline:
                        page = request("read 1")
                        if "rows" in page:
                            break
                        stop.wait(0.15)
                    else:
                        self.fail(f"查询结果未刷新：{page}")
                    first, second, preview = page["rows"]
                    self.assertEqual(first["category"], "采购公告")
                    self.assertEqual(first["url"], f"{origin}/maincms-web/articleJx?type=article&id=deadbeef")
                    self.assertEqual(second["title"], INTENT)
                    self.assertEqual(second["url"], f"{origin}/maincms-web/articleJx?type=article&id=abc123")
                    self.assertEqual(preview["url"], "")

                    request("open 2")
                    deadline = monotonic() + 12
                    saw_unconfirmed_title = False
                    saw_unloaded_projects = False
                    while monotonic() < deadline:
                        article = request("detail projects")
                        if "本条公告的标题" in article.get("waiting", ""):
                            saw_unconfirmed_title = True
                        if "未读到采购项目名称" in article.get("waiting", ""):
                            saw_unloaded_projects = True
                        if "url" in article:
                            break
                        stop.wait(0.15)
                    else:
                        self.fail(f"详情地址未确认：{article}")
                    self.assertTrue(saw_unconfirmed_title)
                    self.assertTrue(saw_unloaded_projects)
                    self.assertEqual(article["url"], f"{origin}/maincms-web/articleJx?type=article&id=abc123")
                    self.assertEqual(article["projects"], ["办公桌椅", "机房改造"])

                    def request_until_ready(command: str) -> ReaderReply:
                        deadline = monotonic() + 12
                        while monotonic() < deadline:
                            reply = request(command)
                            if "waiting" not in reply:
                                return reply
                            stop.wait(0.15)
                        self.fail(f"{command} 超时：{reply}")

                    request_until_ready("return")
                    request_until_ready("open 3")
                    preview_article = request_until_ready("detail projects")
                    self.assertEqual(preview_article["url"], "")
                    self.assertEqual(preview_article["projects"], ["办公桌椅", "机房改造"])
                    self.assertEqual(request_until_ready("return"), {})
            finally:
                server.shutdown()
                thread.join()
