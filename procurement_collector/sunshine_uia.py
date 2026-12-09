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


Request = Callable[[str], ReaderReply]


class Reader:
    def __init__(self, process: subprocess.Popen[str], stop: Event) -> None:
        self.process = process
        self.stop = stop
        self.replies: Queue[str | None] = Queue()
        Thread(target=self._receive, daemon=True).start()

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
            return message
        if self.stop.is_set():
            return {}
        raise SiteError("Windows UI Automation 读取组件响应超时。")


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
        ],
        capture_output=True, encoding="oem", errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=30,
    )
    if result.returncode:
        raise SiteError(f"无法编译 Windows UI Automation 读取组件（{(result.stdout + result.stderr).strip()}）")


@contextmanager
def open_reader(url: str, *, stop: Event) -> Iterator[Request]:
    if sys.platform != "win32":
        raise SiteError("景德镇阳光采购平台采集需要 Windows UI Automation。")
    configured = os.environ.get("PROCUREMENT_SUNSHINE_BROWSER")
    browser_path = Path(configured).expanduser() if configured else APP_DIRECTORY / "browser/chrome.exe"
    if not browser_path.is_file():
        raise SiteError(
            f"找不到 Chrome for Testing（{browser_path}）。源码运行请通过 PROCUREMENT_SUNSHINE_BROWSER "
            f"指定 chrome.exe，现场验收候选版本为 {BROWSER_VERSION}。"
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
                    "--enable-features=UiaProvider", "--new-window", url,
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
                    try:
                        yield Reader(process, stop).request
                    finally:
                        try:
                            process.stdin.close()
                        except BrokenPipeError:
                            pass
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
            finally:
                try:
                    browser.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    browser.terminate()
                    browser.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SiteError(f"无法启动或关闭 Windows UI Automation 采集窗口（{error}）") from error
