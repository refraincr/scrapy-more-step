import json
import sys
import tkinter as tk
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from tkinter import ttk
from typing import Literal
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from openpyxl import load_workbook

from procurement_collector import heimao, jiangxi_procurement
from procurement_collector.__main__ import CollectorWindow
from procurement_collector.collection import CollectionSettings, run_collection
from procurement_collector.model import ModelSettings
from procurement_collector.sources import CollectionSource, Notice, SiteError, SourceEvent
from procurement_collector.sunshine_uia import ReaderReply, ReaderRow, Request


DAY = date(2026, 12, 9)
LINK = "https://example.com/notice/100"
HEADERS = ("公告标题", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态")
MATCH = Notice("机房改造采购公告", DAY, "采购公告", LINK)
INTENT = "某单位政府采购意向公告"
INTENT_LINK = "https://zfcg.jxf.gov.cn/maincms-web/articleJx?type=article&id=836661f4-9ba9-4bc2-917d-8b3cc87f3732"


def fixture_notices() -> Generator[SourceEvent, None, None]:
    yield Notice("机房家具采购公告", DAY, "采购公告", "")
    yield MATCH
    yield Notice("机房改造重复公告", DAY, "采购公告", LINK)
    yield Notice("普通桌椅采购公告", DAY, "采购公告", "")


class InitialResultsTest(TestCase):
    def test_configured_model_is_never_called_and_keyword_exclusions_still_apply(self) -> None:
        send = Mock(side_effect=AssertionError("初筛不得发送模型请求"))
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(DAY, DAY, 1, Path(directory), keywords=("机房",),
                                          excluded_phrases=("机房家具",), model=ModelSettings(api_key="fixture"))
            result = run_collection(settings, report=lambda _: None, initial_only=True, send_model_request=send,
                                    sources=[CollectionSource("甲站", fixture_notices),
                                             CollectionSource("乙站", fixture_notices)])
            send.assert_not_called()
            self.assertRegex(result.workbook.name, r"^采购公告-\d{8}-\d{6}-[a-f0-9]{8}-初筛\.xlsx$")
            self.assertEqual(result.workbook.name, f"采购公告-{result.batch_id}-初筛.xlsx")
            self.assertEqual(list(Path(directory).glob("*.xlsx")), [result.workbook])
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(workbook.sheetnames, ["初筛结果"])
                sheet = workbook["初筛结果"]
                self.assertEqual(list(sheet.values), [
                    HEADERS,
                    (MATCH.title, DAY, "甲站", MATCH.category, LINK, "仅初筛"),
                    (MATCH.title, DAY, "乙站", MATCH.category, LINK, "仅初筛"),
                ])
                self.assertEqual(getattr(sheet["E2"].hyperlink, "target", None), LINK)


@skipUnless(sys.platform == "win32", "Windows Tk desktop")
class DesktopInitialResultsTest(TestCase):
    def test_resume_marks_prior_rounds_and_manual_exclusion_uses_updated_batch(self) -> None:
        @contextmanager
        def open_search(_url: str, *, stop: Event) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                f"search {DAY.isoformat()} {DAY.isoformat()}": {},
                "read 1": {"rows": [{"title": "新机房公告", "url": INTENT_LINK, "day": DAY.isoformat(),
                                    "category": "采购公告", "identity": "新增", "error": ""}], "last": True},
            }
            yield replies.__getitem__

        def controls(parent: tk.Misc) -> Iterator[tk.Misc]:
            for child in parent.winfo_children():
                yield child
                yield from controls(child)

        def wait() -> None:
            deadline = monotonic() + 5
            while window.start_button.instate(["disabled"]) and monotonic() < deadline:
                root.update()
                sleep(0.01)
            self.assertTrue(window.start_button.instate(["!disabled"]), window.log.get("1.0", "end"))

        def resume() -> None:
            window.resume_button.invoke()
            (dialog,) = [w for w in window.winfo_children() if isinstance(w, tk.Toplevel)]
            widgets = list(controls(dialog))
            for w in widgets:
                if isinstance(w, ttk.Spinbox):
                    w.set("1")
            (confirm,) = [w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "开始补采"]
            confirm.invoke()
            wait()

        def opened(button: ttk.Button) -> Path:
            launch.reset_mock()
            button.invoke()
            launch.assert_called_once()
            return Path(launch.call_args.args[0])

        def opened_round() -> tuple[Path, Path]:
            return opened(window.open_excluded_button), opened(window.open_refined_button)

        response = {"choices": [{"message": {"content": json.dumps({"decision": "保留"})}}]}
        with (
            TemporaryDirectory() as directory,
            patch("procurement_collector.__main__.load_saved_model",
                  return_value=ModelSettings("https://model.example/v1", "test-model", "fixture")),
            patch("procurement_collector.__main__.send_request", return_value=json.dumps(response).encode()),
            patch("procurement_collector.__main__.os.startfile") as launch,
            patch("procurement_collector.jiangxi_procurement.open_reader", open_search),
        ):
            path = Path(directory)
            run_collection(CollectionSettings(DAY, DAY, 1, path, keywords=("机房",)),
                           report=lambda _: None, initial_only=True, sources=[
                               CollectionSource("另一站", lambda: (notice for notice in (MATCH,))),
                           ])
            for restart in (False, True):
                root = tk.Tk()
                try:
                    window = CollectorWindow(root)
                    window.keywords_path = path / "keywords.json"
                    window.keywords_path.write_text(json.dumps({"included": ["机房"], "excluded_phrases": []}),
                                                    encoding="utf-8")
                    window.output_directory.set(directory)
                    window.start_date.set(DAY.isoformat())
                    window.end_date.set(DAY.isoformat())
                    if not restart:
                        window.exclude_button.invoke()
                        wait()
                        old = opened_round()
                        self.assertNotIn("补采前生成", window.round_selector.get())
                        resume()
                        self.assertIn("补采前生成", window.round_selector.get())
                        window.exclude_button.invoke()
                        wait()
                        new = opened_round()
                        self.assertNotEqual(old, new)
                        with closing(load_workbook(new[1])) as book:
                            self.assertEqual([r[0] for r in list(book["精筛结果"].values)[1:]],
                                             [MATCH.title, "新机房公告"])
                        resume()  # Only the same link, so the latest round is still current.
                    self.assertNotIn("补采前生成", window.round_selector.get())
                    self.assertEqual(opened_round(), new)
                    window.round_selector.current(1)
                    window.round_selector.event_generate("<<ComboboxSelected>>")
                    self.assertIn("补采前生成", window.round_selector.get())
                    self.assertEqual(opened_round(), old)
                    if restart:
                        # An unreadable pair must not be mistaken for an unversioned legacy round.
                        for book_path in new:
                            book_path.rename(book_path.with_suffix(".backup"))
                            book_path.write_bytes(b"invalid workbook")
                        window.output_directory.set(directory)
                        self.assertIn("版本读取失败", window.round_selector.get())
                        self.assertEqual(opened_round(), new)
                finally:
                    root.destroy()

    def test_resume_merges_the_selected_batch_from_a_high_page(self) -> None:
        for limit, last in ((2, False), (100, True)):
            with self.subTest(limit=limit, last=last):
                log = self._resume_from_high_page(
                    limit, last, expected=(INTENT, "机房缺链接", "机房缺链接", "机房新公告"),
                )
                self.assertIn("追加 4 条", log)

    def test_resume_validates_pages_before_starting(self) -> None:
        self._resume_from_high_page(failure="invalid")

    def test_resume_reports_missing_start_page(self) -> None:
        log = self._resume_from_high_page(failure="missing")
        self.assertIn("采集未完成", log)
        self.assertIn("查询结果没有第 587 页", log)

    def test_resume_reports_unconfirmed_start_page(self) -> None:
        log = self._resume_from_high_page(failure="unconfirmed")
        self.assertIn("采集未完成", log)
        self.assertIn("第 587 页", log)
        self.assertIn("仍显示首页", log)

    def test_resume_keeps_matches_before_later_page_failure(self) -> None:
        log = self._resume_from_high_page(failure="read", expected=(INTENT, "机房缺链接"))
        self.assertIn("采集未完成", log)
        self.assertIn("第 588 页 · 已完成 1 页 · 浏览器读取中断", log)
        self.assertIn("追加 2 条", log)

    def test_resume_locked_workbook_stays_readable(self) -> None:
        log = self._resume_from_high_page(failure="locked")
        self.assertIn("无法保存初筛工作簿", log)
        self.assertIn("占用", log)
        self.assertNotIn("已追加", log)

    def _resume_from_high_page(
        self, max_pages: int = 2, last: bool = False, *,
        failure: Literal["", "invalid", "missing", "unconfirmed", "read", "locked"] = "",
        expected: tuple[str, ...] = (),
    ) -> str:
        start = date(2026, 12, 1)
        next_link = INTENT_LINK.replace("836661f4", "cdc055c3")
        other_link = INTENT_LINK.replace("836661f4", "deadbeef")

        def row(title: str, url: str = "", identity: str = "") -> ReaderRow:
            return {"title": title, "url": url, "day": DAY.isoformat(), "category": "采购公告",
                    "identity": identity or title, "error": ""}

        @contextmanager
        def open_search(_url: str, *, stop: Event) -> Iterator[Request]:
            replies: dict[str, ReaderReply] = {
                f"search {start.isoformat()} {DAY.isoformat()}": {},
                "read 1": {"rows": [row("首页新到机房公告", other_link)], "last": False},
                "jump 587": {},
                "read 587": {"rows": [
                    row("机房旧公告改名", next_link), row(INTENT, INTENT_LINK),
                    row("排除机房家具公告", other_link), row("机房缺链接", identity="缺链接一"),
                ], "last": False},
                "open 2": {},
                "detail projects": {"projects": ["机房监控改造"]},
                "open 4": {},
                "detail": {"url": ""},
                "return": {},
                "next 588": {},
                "read 588": {"rows": [
                    row("机房同轮重复", INTENT_LINK), row("机房缺链接", identity="缺链接二"), row("机房新公告", other_link),
                ], "last": last},
                "open 1": {},
            }
            if failure == "missing":
                replies["read 1"]["last"] = True
            if failure == "unconfirmed":
                replies["read 587"] = {"waiting": "仍显示首页"}

            def request(command: str) -> ReaderReply:
                if failure == "read" and command == "read 588":
                    raise SiteError("浏览器读取中断")
                return replies[command]

            yield request

        with (
            TemporaryDirectory() as directory,
            patch("procurement_collector.__main__.load_saved_model", return_value=None),
            patch("procurement_collector.jiangxi_procurement.open_reader", open_search),
        ):
            path = Path(directory)
            settings = CollectionSettings(start, DAY, 1, path, keywords=("机房",))
            old = Notice("原有机房公告", DAY, "采购公告", next_link)
            foreign = Notice("另一站同链接的机房公告", DAY, "采购公告", other_link)
            original = run_collection(settings, report=lambda _: None, initial_only=True, sources=[
                CollectionSource(jiangxi_procurement.SOURCE, lambda: (notice for notice in (old,))),
                CollectionSource("另一公告来源", lambda: (notice for notice in (foreign,))),
            ])
            other_batch = run_collection(settings, report=lambda _: None, initial_only=True, sources=[])
            original_contents = original.workbook.read_bytes()
            other_contents = other_batch.workbook.read_bytes()
            root = tk.Tk()
            try:
                window = CollectorWindow(root)
                window.keywords_path = path / "keywords.json"
                window.keywords_path.write_text(
                    json.dumps({"included": ["机房"], "excluded_phrases": ["机房家具"]}), encoding="utf-8")
                window.output_directory.set(directory)
                window.start_date.set(start.isoformat())
                window.end_date.set(DAY.isoformat())
                batch = list(window.batches).index(original.batch_id or "")
                window.batch_selector.current(batch)
                window.batch_selector.event_generate("<<ComboboxSelected>>")
                window.resume_button.invoke()
                (dialog,) = [child for child in window.winfo_children() if isinstance(child, tk.Toplevel)]

                def controls(parent: tk.Misc) -> Iterator[tk.Misc]:
                    for child in parent.winfo_children():
                        yield child
                        yield from controls(child)

                widgets = tuple(controls(dialog))
                confirmation = "\n".join(widget.get("1.0", "end") for widget in widgets if isinstance(widget, tk.Text))
                for text in (original.workbook.name, start.isoformat(), DAY.isoformat(), "机房", "机房家具"):
                    self.assertIn(text, confirmation)
                first, limit = [widget for widget in widgets if isinstance(widget, ttk.Spinbox)]
                first.set("587")
                limit.set(str(max_pages))
                (confirm,) = [widget for widget in widgets
                              if isinstance(widget, ttk.Button) and widget.cget("text") == "开始补采"]
                if failure == "invalid":
                    for field, value in ((first, "0"), (limit, "-1"), (first, "1.5")):
                        first.set("587")
                        limit.set("2")
                        field.set(value)
                        with patch("tkinter.messagebox.showerror") as error:
                            confirm.invoke()
                        messages = [str(w.cget("text")) for w in controls(dialog) if isinstance(w, ttk.Label)]
                        self.assertIn("必须是正整数", str(error.call_args) + "".join(messages))
                        self.assertTrue(dialog.winfo_exists())
                    self.assertEqual(original.workbook.read_bytes(), original_contents)
                    return ""

                with (
                    original.workbook.open("rb") if failure == "locked" else nullcontext(),
                    patch.object(jiangxi_procurement, "WAIT_SECONDS", 0),
                ):
                    confirm.invoke()
                    deadline = monotonic() + 5
                    while window.start_button.instate(["disabled"]) and monotonic() < deadline:
                        root.update()
                        sleep(0.01)
                log = window.log.get("1.0", "end")
                self.assertEqual(window.result, original.workbook)
                self.assertEqual(set(path.glob("*.xlsx")), {original.workbook, other_batch.workbook})
                self.assertEqual(other_batch.workbook.read_bytes(), other_contents)
                with closing(load_workbook(original.workbook)) as workbook:
                    rows = list(workbook["初筛结果"].values)
                titles = [record[0] for record in rows[1:]]
                self.assertEqual(titles, [old.title, foreign.title, *expected], log)
                self.assertEqual(rows[2][2], "另一公告来源")
                if expected:
                    self.assertEqual(rows[3][4], INTENT_LINK)
                    self.assertIsNone(rows[4][4])
                else:
                    self.assertEqual(original.workbook.read_bytes(), original_contents)
                if not failure:
                    self.assertEqual(window.status.get(), "完成", log)
                    self.assertIsNone(rows[5][4])
                return log
            finally:
                root.destroy()

    def test_start_and_open_the_latest_complete_partial_and_interrupted_batches(self) -> None:
        ready_to_stop = Event()
        release_source = Event()
        expected = "完成"

        def intent_row(title: str) -> ReaderRow:
            return {"title": title, "url": INTENT_LINK, "day": DAY.isoformat(),
                    "category": "采购意向", "identity": title, "error": ""}

        @contextmanager
        def open_search(_url: str, *, stop: Event) -> Iterator[Request]:
            rows = [intent_row(INTENT), intent_row("机房采购意向")]
            if expected == "部分站点未完成":
                rows += [intent_row("无法打开的采购意向"), intent_row("项目名称缺失的采购意向")]
            rows.append({"title": "机房维护", "url": INTENT_LINK.replace("836661f4", "cdc055c3"),
                         "day": DAY.isoformat(), "category": "采购公告", "identity": "机房维护", "error": ""})
            replies: dict[str, ReaderReply] = {
                f"search {DAY.isoformat()} {DAY.isoformat()}": {},
                "read 1": {"rows": rows, "last": True},
                "return": {},
            }
            projects = {"open 1": ["办公桌椅", "机房改造", "机房监控"], "open 2": ["办公桌椅"], "open 4": []}
            position = ""

            def request(command: str) -> ReaderReply:
                nonlocal position
                if command == "open 3":
                    raise SiteError("公告行没有可调用的详情入口。")
                if command in projects:
                    position = command
                    return {}
                if command == "detail projects":
                    return {"projects": projects[position]}
                return replies[command]

            yield request

        def read_first_source(_fetch: heimao.FetchHtml, _max_pages: int) -> Generator[SourceEvent, None, None]:
            yield from fixture_notices()
            if expected == "中断":
                ready_to_stop.set()
                release_source.wait(5)

        with (
            TemporaryDirectory() as directory,
            patch("procurement_collector.__main__.load_saved_model", return_value=None),
            patch("procurement_collector.jiangxi_procurement.open_reader", open_search),
            patch("procurement_collector.heimao.read_notices", read_first_source),
            patch("procurement_collector.collection.refine_title", return_value=False) as refine,
            patch("procurement_collector.__main__.os.startfile") as open_file,
            patch("procurement_collector.__main__.messagebox.showerror") as show_error,
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                window = CollectorWindow(root)
                window.model_settings = ModelSettings(api_key="fixture")
                window.keywords_path = Path(directory) / window.keywords_path.name
                window.keywords_path.with_suffix(".txt").write_text("机房\n", encoding="utf-8")
                keyword_settings = {"included": ["机房"], "excluded_phrases": ["机房家具"]}
                window.keywords_path.with_suffix(".json").write_text(json.dumps(keyword_settings), encoding="utf-8")
                window.output_directory.set(directory)
                window.start_date.set(DAY.isoformat())
                window.end_date.set(DAY.isoformat())
                window.source_options[jiangxi_procurement.SOURCE][0].set(True)
                saved_files: set[Path] = set()
                for expected in ("完成", "部分站点未完成", "中断"):
                    window.start_button.invoke()
                    if expected == "中断":
                        self.assertTrue(ready_to_stop.wait(5))
                        window.stop_button.invoke()
                        release_source.set()
                    deadline = monotonic() + 5
                    while window.start_button.instate(["disabled"]) and monotonic() < deadline:
                        root.update()
                        sleep(0.01)
                    show_error.assert_not_called()
                    refine.assert_not_called()
                    log = window.log.get("1.0", "end")
                    self.assertEqual(window.status.get(), expected, log)
                    self.assertEqual(
                        window.open_button.cget("text"),
                        "打开初筛结果" if expected == "完成" else "打开已保存的初筛",
                    )
                    window.open_button.invoke()
                    new_files = set(Path(directory).glob("*.xlsx"))
                    self.assertTrue(saved_files <= new_files)
                    (workbook_path,) = new_files - saved_files
                    saved_files = new_files
                    open_file.assert_called_once_with(workbook_path)
                    open_file.reset_mock()
                    with closing(load_workbook(workbook_path)) as workbook:
                        titles = [cell.value for cell in workbook["初筛结果"]["A"]][1:]
                        expected_titles = [MATCH.title] if expected == "中断" else [MATCH.title, INTENT, "机房维护"]
                        self.assertEqual(titles, expected_titles)
                    self.assertIs(window.primary_action, window.open_button)
                    self.assertIn(f"已保存初筛 {len(expected_titles)} 条", window.task_summary.get())
                    if expected == "部分站点未完成":
                        self.assertIn(f"未完成：{jiangxi_procurement.SOURCE}", window.task_summary.get())
                        self.assertIn("公告行没有可调用的详情入口", log)
                        self.assertIn("未读到采购项目名称", log)
            finally:
                release_source.set()
                root.destroy()
