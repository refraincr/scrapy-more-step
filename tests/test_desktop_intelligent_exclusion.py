import json
import os
import sys
import tkinter as tk
from collections.abc import Generator, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import date, datetime
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic, sleep
from tkinter import ttk
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector import heimao, jiangxi_procurement
from procurement_collector.__main__ import CollectorWindow
from procurement_collector.model import ModelSettings
from procurement_collector.sources import Notice, SourceEvent
from procurement_collector.sunshine_uia import ReaderReply, Request as ReaderRequest


DAY = date(2026, 12, 9)
HEADERS = ("公告标题", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态")
TITLES = (
    "普通办公桌椅采购", "智慧消防系统采购", "办公桌椅及视频监控平台采购",
    "网络维护采购", "系统维护采购", "数字化项目采购", "办公桌椅补充采购",
)
INTENT = "某单位政府采购意向公告"
INTENT_LINK = "https://zfcg.jxf.gov.cn/maincms-web/articleJx?type=article&id=836661f4-9ba9-4bc2-917d-8b3cc87f3732"


def fixed_notices(_fetch: heimao.FetchHtml, _max_pages: int) -> Generator[SourceEvent, None, None]:
    for number, title in enumerate(TITLES):
        yield Notice(title, DAY, "采购公告", f"https://example.com/notices/{number}")


@contextmanager
def fixed_intent(_url: str, *, stop: Event) -> Iterator[ReaderRequest]:
    replies: dict[str, ReaderReply] = {
        f"search {DAY.isoformat()} {DAY.isoformat()}": {},
        "read 1": {"rows": [{"title": INTENT, "url": INTENT_LINK, "day": DAY.isoformat(),
                             "category": "采购意向", "identity": INTENT, "error": ""}], "last": True},
        "open 1": {},
        "detail projects": {"projects": ["视频监控平台升级"]},
        "return": {},
    }
    yield replies.__getitem__


@skipUnless(sys.platform == "win32", "Windows Tk desktop")
class DesktopIntelligentExclusionTest(TestCase):
    def test_reopen_batches_and_switch_between_saved_exclusion_rounds(self) -> None:
        title = TITLES[0]
        exclude = True
        reason = "标题明确仅采购普通办公家具。"

        def read_notices(_fetch: heimao.FetchHtml, _max_pages: int) -> Iterator[SourceEvent]:
            yield Notice(title, DAY, "采购公告", "https://example.com/notice")

        def send(_request: Request, _timeout: float) -> bytes:
            decision = {"decision": "排除", "reason": reason} if exclude else {"decision": "保留"}
            return json.dumps({"choices": [{"message": {"content": json.dumps(decision)}}]}).encode()

        with (
            TemporaryDirectory() as temporary,
            patch("procurement_collector.__main__.load_saved_model",
                  return_value=ModelSettings("https://model.example/v1", "test-model", "fixture")),
            patch("procurement_collector.heimao.read_notices", read_notices),
            patch("procurement_collector.__main__.send_request", send),
            patch("procurement_collector.__main__.os.startfile") as open_file,
            patch("procurement_collector.__main__.messagebox.showerror", side_effect=AssertionError),
            patch("procurement_collector.exclusion.datetime", wraps=datetime) as round_clock,
        ):
            directory = Path(temporary)
            round_clock.now.side_effect = [datetime(2026, 12, 10, 10, 0, 0, microsecond)
                                           for microsecond in (123456, 654321)]

            def opened(button: ttk.Button) -> Path:
                open_file.reset_mock()
                button.invoke()
                open_file.assert_called_once()
                (path,) = open_file.call_args.args
                assert isinstance(path, Path)
                return path

            @contextmanager
            def start_desktop() -> Iterator[tuple[tk.Tk, CollectorWindow]]:
                root = tk.Tk()
                root.withdraw()
                try:
                    window = CollectorWindow(root)
                    window.output_directory.set(temporary)
                    yield root, window
                finally:
                    root.destroy()

            def select(selector: ttk.Combobox, value: str) -> None:
                labels = window.batch_labels if selector is window.batch_selector else window.round_labels
                selector.set(next(label for label, run_id in labels.items() if run_id == value))
                selector.event_generate("<<ComboboxSelected>>")

            with start_desktop() as (root, window):
                window.keywords_path = directory / "keywords.json"
                window.keywords_path.write_text(json.dumps({
                    "included": ["办公桌椅", "网络"], "excluded_phrases": [],
                }), encoding="utf-8")
                window.start_date.set(DAY.isoformat())
                window.end_date.set(DAY.isoformat())
                window.start_button.invoke()
                self.wait_for_idle(root, window)
                first = opened(window.open_button)
                first_bytes = first.read_bytes()
                window.exclude_button.invoke()
                self.wait_for_idle(root, window)
                old_excluded = opened(window.open_excluded_button)
                old_refined = opened(window.open_refined_button)
                old_round = window.round_labels[window.round_selector.get()]
                title = "其他单位网络采购"
                window.start_button.invoke()
                self.wait_for_idle(root, window)
                second = opened(window.open_button)
                self.assertNotEqual(second, first)
                self.assertTrue(window.open_excluded_button.instate(["disabled"]))
            with start_desktop() as (root, window):
                self.assertEqual(len(window.batch_selector["values"]), 2)
                batch_id = first.stem.removeprefix("采购公告-").removesuffix("-初筛")
                select(window.batch_selector, batch_id)
                self.assertEqual(opened(window.open_button), first)
                self.assertEqual(opened(window.open_excluded_button), old_excluded)
                self.assertEqual(opened(window.open_refined_button), old_refined)
                exclude = False
                window.exclude_button.invoke()
                self.wait_for_idle(root, window)
                new_excluded = opened(window.open_excluded_button)
                new_refined = opened(window.open_refined_button)
                new_round = window.round_labels[window.round_selector.get()]
                self.assertNotEqual(new_round, old_round)
                for round_id, excluded, refined in (
                    (old_round, old_excluded, old_refined), (new_round, new_excluded, new_refined),
                ):
                    self.assertRegex(round_id, r"^20261210-100000(?:\.\d{6})?-[a-f0-9]{8}$")
                    self.assertEqual(excluded.name, f"采购公告-{batch_id}-{round_id}-排除.xlsx")
                    self.assertEqual(refined.name, f"采购公告-{batch_id}-{round_id}-精筛.xlsx")

            # Partial rounds and legacy single-workbook exports may be present in the output folder.
            (directory / f"采购公告-{batch_id}-20991231-235959-12345678-精筛.xlsx").write_bytes(new_refined.read_bytes())
            (directory / "采购公告-20261201-100000-12345678.xlsx").write_bytes(first_bytes)
            os.utime(old_refined, ns=(0, new_refined.stat().st_mtime_ns + 2_000_000_000))
            legacy_round = "20261201-100000-12345678"
            for label, path in (("排除", old_excluded), ("精筛", old_refined)):
                (directory / f"采购公告-{batch_id}-{legacy_round}-{label}.xlsx").write_bytes(path.read_bytes())

            with start_desktop() as (_, window):
                self.assertEqual(len(window.batch_selector["values"]), 2)
                select(window.batch_selector, second.stem.removeprefix("采购公告-").removesuffix("-初筛"))
                self.assertEqual(opened(window.open_button), second)
                self.assertEqual(self.read_rows(second, "初筛结果", HEADERS)[0][0], title)
                self.assertTrue(window.open_refined_button.instate(["disabled"]))
                select(window.batch_selector, batch_id)
                self.assertEqual(window.round_labels[window.round_selector.get()], new_round)
                self.assertEqual(tuple(window.round_labels.values()), (new_round, old_round, legacy_round))
                self.assertEqual(opened(window.open_excluded_button), new_excluded)
                self.assertEqual(opened(window.open_refined_button), new_refined)
                select(window.round_selector, old_round)
                self.assertEqual(opened(window.open_button), first)
                self.assertEqual(opened(window.open_excluded_button), old_excluded)
                self.assertEqual(opened(window.open_refined_button), old_refined)
                self.assertEqual(first.read_bytes(), first_bytes)
                (initial_row,) = self.read_rows(first, "初筛结果", HEADERS)
                self.assertEqual(self.read_rows(old_excluded, "排除结果", (*HEADERS, "排除理由")),
                                 [(*initial_row[:5], "已排除", reason)])
                self.assertEqual(self.read_rows(old_refined, "精筛结果", HEADERS), [])
                self.assertEqual(self.read_rows(new_excluded, "排除结果", (*HEADERS, "排除理由")), [])
                self.assertEqual(self.read_rows(new_refined, "精筛结果", HEADERS), [(*initial_row[:5], "保留")])

    def test_manual_exclusion_opens_a_complete_partition_of_the_saved_batch(self) -> None:
        received: list[str] = []
        lock = Lock()
        four_requests = Event()
        release_requests = Event()
        active = peak = 0
        keep_all = False
        reason = "标题明确仅采购普通办公家具。\n配套安装也属于家具采购。"

        def send(request: Request, timeout: float) -> bytes:
            nonlocal active, peak
            self.assertEqual(request.full_url, "https://model.example/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer fixture")
            assert isinstance(request.data, bytes)
            body = json.loads(request.data)
            self.assertEqual(body["model"], "test-model")
            system, user = body["messages"]
            self.assertEqual(system["role"], "system")
            self.assertIn("能源托管", system["content"])
            self.assertIn("网络弱电", system["content"])
            self.assertEqual(user["role"], "user")
            payload = json.loads(user["content"])
            title = payload["title"]
            self.assertEqual(payload, {"title": title})
            with lock:
                received.append(title)
                active += 1
                peak = max(peak, active)
                if active == 4:
                    four_requests.set()
            try:
                self.assertTrue(release_requests.wait(5))
                if keep_all:
                    decision = json.dumps({"decision": "保留"})
                elif title == TITLES[0]:
                    decision = json.dumps({"decision": "排除", "reason": reason})
                elif title == TITLES[3]:
                    raise TimeoutError
                elif title == TITLES[4]:
                    raise HTTPError(request.full_url, 402, "quota", Message(), BytesIO(b"{}"))
                elif title == TITLES[5]:
                    decision = "无法解析"
                elif title == TITLES[6]:
                    decision = json.dumps({"decision": "排除", "reason": "  "})
                else:
                    decision = json.dumps({"decision": "保留"})
                return json.dumps({"choices": [{"message": {"content": decision}}]}).encode()
            finally:
                with lock:
                    active -= 1

        with (
            TemporaryDirectory() as directory,
            patch("procurement_collector.__main__.load_saved_model",
                  return_value=ModelSettings("https://model.example/v1", "test-model", "fixture")),
            patch("procurement_collector.heimao.read_notices", fixed_notices),
            patch("procurement_collector.jiangxi_procurement.open_reader", fixed_intent),
            patch("procurement_collector.__main__.send_request", send),
            patch("procurement_collector.__main__.os.startfile") as open_file,
            patch("procurement_collector.__main__.messagebox.showerror") as show_error,
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                window = CollectorWindow(root)
                window.output_directory.set(directory)
                self.assertTrue(window.exclude_button.instate(["disabled"]))
                initial = self.collect_initial(root, window, Path(directory))
                self.assertEqual(received, [])
                window.open_button.invoke()
                open_file.assert_called_once_with(initial)
                initial_contents = initial.read_bytes()
                initial_rows = self.read_rows(initial, "初筛结果", HEADERS)
                self.assertEqual([row[0] for row in initial_rows], [*TITLES, INTENT])

                window.exclude_button.invoke()
                try:
                    self.assertTrue(four_requests.wait(5))
                finally:
                    release_requests.set()
                self.wait_for_idle(root, window)
                self.assertEqual(peak, 4)
                self.assertCountEqual(received, TITLES)
                self.assertEqual(window.status.get(), "智能排除完成", window.log.get("1.0", "end"))
                self.assertIn("排除 1 条 · 未完成判断 4 条", window.task_summary.get())
                self.assertIs(window.primary_action, window.open_refined_button)
                log = window.log.get("1.0", "end")
                for failure in ("模型请求超时", "模型额度不足", "无法解析模型回复"):
                    self.assertIn(failure, log)
                self.assertEqual(initial.read_bytes(), initial_contents)

                open_file.reset_mock()
                window.open_excluded_button.invoke()
                (excluded,) = open_file.call_args.args
                window.open_refined_button.invoke()
                (refined,) = open_file.call_args.args
                prefix = initial.stem.removesuffix("-初筛")
                self.assertTrue(excluded.name.startswith(prefix + "-"))
                self.assertEqual(excluded.stem.removesuffix("-排除"), refined.stem.removesuffix("-精筛"))
                self.assertEqual(set(Path(directory).glob("*.xlsx")), {initial, excluded, refined})
                self.assertEqual(self.read_rows(excluded, "排除结果", (*HEADERS, "排除理由")),
                                 [(*initial_rows[0][:5], "已排除", reason)])
                self.assertEqual(self.read_rows(refined, "精筛结果", HEADERS), [
                    (*row[:5], status) for row, status in zip(initial_rows[1:],
                        ("保留", "保留", "未完成判断", "未完成判断", "未完成判断", "未完成判断", "保留"),
                        strict=True)
                ])

                keep_all = True
                open_file.reset_mock()
                window.exclude_button.invoke()
                self.wait_for_idle(root, window)
                window.open_excluded_button.invoke()
                (empty_excluded,) = open_file.call_args.args
                self.assertEqual(self.read_rows(empty_excluded, "排除结果", (*HEADERS, "排除理由")), [])
                self.assertEqual(initial.read_bytes(), initial_contents)
                show_error.assert_not_called()
            finally:
                release_requests.set()
                root.destroy()

    def test_interrupted_exclusion_opens_results_with_completed_and_pending_notices(self) -> None:
        received: list[str] = []
        lock = Lock()
        first_four_started = Event()
        next_request_started = Event()
        release_pending = Event()
        reason = "标题明确仅采购普通办公家具。"

        def send(request: Request, _timeout: float) -> bytes:
            assert isinstance(request.data, bytes)
            title = json.loads(json.loads(request.data)["messages"][1]["content"])["title"]
            with lock:
                received.append(title)
                if len(received) == 4:
                    first_four_started.set()
                if len(received) == 5:
                    next_request_started.set()
            if title == TITLES[0]:
                self.assertTrue(first_four_started.wait(5))
            else:
                self.assertTrue(release_pending.wait(5))
            decision = json.dumps({"decision": "排除", "reason": reason})
            return json.dumps({"choices": [{"message": {"content": decision}}]}).encode()

        with (
            TemporaryDirectory() as directory,
            patch("procurement_collector.__main__.load_saved_model",
                  return_value=ModelSettings("https://model.example/v1", "test-model", "fixture")),
            patch("procurement_collector.heimao.read_notices", fixed_notices),
            patch("procurement_collector.jiangxi_procurement.open_reader", fixed_intent),
            patch("procurement_collector.__main__.send_request", send),
            patch("procurement_collector.__main__.os.startfile") as open_file,
        ):
            root = tk.Tk()
            root.withdraw()
            window = CollectorWindow(root)
            try:
                initial = self.collect_initial(root, window, Path(directory))
                initial_contents = initial.read_bytes()
                initial_rows = self.read_rows(initial, "初筛结果", HEADERS)
                self.assertEqual([row[0] for row in initial_rows], [*TITLES, INTENT])

                window.exclude_button.invoke()
                self.assertTrue(next_request_started.wait(5))
                self.assertTrue(window.stop_button.instate(["!disabled"]))
                self.assertEqual(window.stop_button.cget("text"), "中断智能排除")
                window.stop_button.invoke()
                self.assertEqual(window.status.get(), "中断中")
                self.assertTrue(window.stop_button.instate(["disabled"]))
                release_pending.set()
                self.wait_for_idle(root, window)
                self.assertEqual(window.status.get(), "智能排除已中断", window.log.get("1.0", "end"))
                self.assertIn("排除 1 条 · 未完成判断 6 条", window.task_summary.get())
                self.assertCountEqual(received, TITLES[:5])

                window.open_button.invoke()
                open_file.assert_called_once_with(initial)
                window.open_excluded_button.invoke()
                (excluded,) = open_file.call_args.args
                window.open_refined_button.invoke()
                (refined,) = open_file.call_args.args
                self.assertEqual(set(Path(directory).glob("*.xlsx")), {initial, excluded, refined})
                self.assertEqual(self.read_rows(excluded, "排除结果", (*HEADERS, "排除理由")),
                                 [(*initial_rows[0][:5], "已排除", reason)])
                self.assertEqual(self.read_rows(refined, "精筛结果", HEADERS), [
                    *((*row[:5], "未完成判断") for row in initial_rows[1:-1]),
                    (*initial_rows[-1][:5], "保留"),
                ])
                self.assertEqual(initial.read_bytes(), initial_contents)
            finally:
                release_pending.set()
                try:
                    self.wait_for_idle(root, window)
                finally:
                    root.destroy()

    def collect_initial(self, root: tk.Tk, window: CollectorWindow, directory: Path) -> Path:
        window.keywords_path = directory / "keywords.json"
        window.keywords_path.write_text(json.dumps({
            "included": ["办公桌椅", "智慧", "网络", "系统", "数字化", "视频监控"],
            "excluded_phrases": [],
        }), encoding="utf-8")
        window.output_directory.set(str(directory))
        window.start_date.set(DAY.isoformat())
        window.end_date.set(DAY.isoformat())
        window.source_options[jiangxi_procurement.SOURCE][0].set(True)
        window.start_button.invoke()
        self.wait_for_idle(root, window)
        (initial,) = directory.glob("*.xlsx")
        return initial

    def wait_for_idle(self, root: tk.Tk, window: CollectorWindow) -> None:
        deadline = monotonic() + 5
        while window.start_button.instate(["disabled"]) and monotonic() < deadline:
            root.update()
            sleep(0.01)
        self.assertTrue(window.start_button.instate(["!disabled"]), window.log.get("1.0", "end"))

    def read_rows(self, path: Path, sheet_name: str, headers: tuple[str, ...]) -> Sequence[tuple[object, ...]]:
        with closing(load_workbook(path)) as workbook:
            sheet = workbook[sheet_name]
            actual_headers, *rows = list(sheet.values)
            self.assertEqual(actual_headers, headers)
            for cell in sheet["E"][1:]:
                self.assertEqual(getattr(cell.hyperlink, "target", None), cell.value)
            return rows
