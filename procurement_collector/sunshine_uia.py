"""Launch an isolated Chrome window and exchange page snapshots with the UIA reader."""

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from typing import TypedDict, cast

from .sources import SiteError


COMPONENT = "sunshine_uia.exe"
BROWSER_VERSION = "145.0.7632.6"
APP_DIRECTORY = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]


class ReaderRow(TypedDict):
    title: str
    day: str
    category: str
    url: str
    identity: str
    error: str


class ReaderReply(TypedDict, total=False):
    error: str
    waiting: str
    rows: list[ReaderRow]
    total: int | None
    last: bool
    descending: bool
    url: str
    projects: list[str]


Request = Callable[[str], ReaderReply]


class Reader:
    def __init__(self, process: subprocess.Popen[str], stop: Event) -> None:
        self.process = process
        self.stop = stop
        self.replies: Queue[str | None] = Queue()
        self.receiver = Thread(target=self._receive, daemon=True)
        self.receiver.start()

    def _receive(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.replies.put(line)
        finally:
            self.replies.put(None)

    def request(self, command: str) -> ReaderReply:
        if self.stop.is_set():
            return {}
        assert self.process.stdin is not None
        try:
            self.process.stdin.write(command + "\n")
            self.process.stdin.flush()
        except OSError as error:
            raise SiteError(f"无法向 Windows UI Automation 读取组件发送请求（{error}）") from error
        deadline = monotonic() + 15
        while not self.stop.is_set() and monotonic() < deadline:
            try:
                line = self.replies.get(timeout=0.2)
            except Empty:
                continue
            if line is None:
                raise SiteError("Windows UI Automation 读取组件提前退出。")
            try:
                reply: object = json.loads(line)
            except ValueError as error:
                raise SiteError("Windows UI Automation 读取组件返回无效数据。") from error
            if not isinstance(reply, dict):
                raise SiteError("Windows UI Automation 读取组件返回无效数据。")
            message = cast(ReaderReply, reply)
            if failure := message.get("error"):
                raise SiteError(failure)
            if "rows" in reply:
                rows = reply["rows"]
                if not isinstance(rows, list):
                    raise SiteError("Windows UI Automation 读取组件返回的公告列表无效。")
                message["rows"] = [_reader_row(row) for row in rows]
            if message.get("total") is not None and type(message["total"]) is not int:
                raise SiteError("Windows UI Automation 读取组件返回的公告总数无效。")
            if "url" in message and not isinstance(message["url"], str):
                raise SiteError("Windows UI Automation 读取组件返回的详情链接无效。")
            if "projects" in message:
                projects = message["projects"]
                if not isinstance(projects, list) or not all(isinstance(name, str) for name in projects):
                    raise SiteError("Windows UI Automation 读取组件返回的采购项目名称无效。")
            return message
        if self.stop.is_set():
            return {}
        raise SiteError("Windows UI Automation 读取组件响应超时。")


def _reader_row(row: object) -> ReaderRow:
    fields = ("title", "day", "category", "url", "identity", "error")
    if isinstance(row, dict) and all(isinstance(row.get(field), str) for field in fields):
        return cast(ReaderRow, row)
    return {
        "title": "", "day": "", "category": "", "url": "", "identity": "",
        "error": "Windows UI Automation 读取组件返回的公告字段无效。",
    }


def browser_executable() -> Path:
    configured = os.environ.get("PROCUREMENT_SUNSHINE_BROWSER")
    return Path(configured).expanduser() if configured else APP_DIRECTORY / "browser/chrome.exe"


def build_reader(output: Path) -> None:
    framework_root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET"
    framework = framework_root / "Framework64/v4.0.30319"
    if not (framework / "csc.exe").is_file():
        framework = framework_root / "Framework/v4.0.30319"
    compiler = framework / "csc.exe"
    if not compiler.is_file():
        raise SiteError("找不到 Windows .NET Framework 的 C# 编译器。")
    result = subprocess.run(
        [
            str(compiler), "/nologo", "/target:exe", "/optimize+", "/codepage:65001",
            f"/out:{output}",
            f"/reference:{framework / 'WPF/UIAutomationClient.dll'}",
            f"/reference:{framework / 'WPF/UIAutomationTypes.dll'}",
            f"/reference:{framework / 'System.Web.Extensions.dll'}",
            str(Path(__file__).with_name("sunshine_reader.cs")),
            str(Path(__file__).with_name("jiangxi_procurement_reader.cs")),
        ],
        capture_output=True, encoding="oem", errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=30,
    )
    if result.returncode:
        raise SiteError(f"无法编译 Windows UI Automation 读取组件（{(result.stdout + result.stderr).strip()}）")


@contextmanager
def open_reader(url: str, *, stop: Event) -> Iterator[Request]:
    if sys.platform != "win32":
        raise SiteError("此公告来源需要 Windows UI Automation。")
    browser_path = browser_executable()
    if not browser_path.is_file():
        raise SiteError(
            f"找不到 Chrome for Testing（{browser_path}）。已验收版本为 {BROWSER_VERSION}。"
            "源码运行默认查找项目根目录的 browser\\chrome.exe，请保留完整的浏览器目录。"
            "若设置了 PROCUREMENT_SUNSHINE_BROWSER，请核对它指向的 chrome.exe 路径。"
        )
    component = APP_DIRECTORY / COMPONENT
    try:
        with TemporaryDirectory(prefix="procurement-sunshine-", ignore_cleanup_errors=True) as directory:
            work = Path(directory)
            if not component.is_file():
                if getattr(sys, "frozen", False):
                    raise SiteError(f"Windows 交付包缺少 {COMPONENT}，请完整解压交付包。")
                component = work / COMPONENT
                build_reader(component)
            if stop.is_set():
                yield lambda _command: {}
                return
            browser = subprocess.Popen(
                [
                    str(browser_path.resolve()), f"--user-data-dir={work / 'profile'}", "--no-first-run",
                    "--no-default-browser-check", "--force-renderer-accessibility",
                    "--enable-features=UiaProvider", "--disable-backgrounding-occluded-windows", "--new-window", url,
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                with subprocess.Popen(
                    [str(component), str(browser.pid), url],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
                ) as process:
                    assert process.stdin is not None
                    reader = Reader(process, stop)
                    try:
                        yield reader.request
                    finally:
                        try:
                            process.stdin.close()
                        except BrokenPipeError:
                            pass
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=3)
                        reader.receiver.join(timeout=1)
            finally:
                try:
                    browser.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    browser.terminate()
                    browser.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SiteError(f"无法启动或关闭 Windows UI Automation 采集窗口（{error}）") from error
