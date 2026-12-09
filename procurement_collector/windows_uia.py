"""Read and operate a dedicated Chromium window through Windows UI Automation."""

import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from html import escape
from pathlib import Path
from subprocess import Popen
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

from .sources import SiteError


@dataclass(frozen=True)
class Element:
    name: str = ""
    class_name: str = ""
    value: str = ""
    children: tuple["Element", ...] = ()
    invoke: Callable[[], None] | None = None
    read_error: str = ""

    def walk(self) -> Iterator["Element"]:
        yield self
        for child in self.children:
            yield from child.walk()

    def has_class(self, name: str) -> bool:
        return name in self.class_name.split()


ReadDocument = Callable[[], Element | None]
ELEMENT_NOT_AVAILABLE = 0x80040201


def _element_unavailable(hresult: int) -> bool:
    return hresult & 0xFFFFFFFF == ELEMENT_NOT_AVAILABLE


def _launch_command(marker: Path) -> list[str]:
    import winreg

    configured = os.environ.get("PROCUREMENT_SUNSHINE_BROWSER")
    if configured:
        executable = Path(configured)
        if not executable.is_file():
            raise SiteError(f"找不到配置的采集浏览器（{executable}）")
    else:
        for name in ("chrome.exe", "msedge.exe"):
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{name}") as key:
                        executable = Path(os.path.expandvars(winreg.QueryValue(key, None).strip('"')))
                        if executable.is_file():
                            break
                except OSError:
                    continue
            else:
                continue
            break
        else:
            raise SiteError("找不到 Chrome 或 Edge。请安装浏览器或配置 PROCUREMENT_SUNSHINE_BROWSER。")

    command = [str(executable), "--new-window"]
    if profile := os.environ.get("PROCUREMENT_SUNSHINE_PROFILE"):
        command.append(f"--profile-directory={profile}")
    return [*command, marker.as_uri()]


class _Automation:
    def __init__(self, api: Any, client: Any, item_class: str) -> None:
        # comtypes generates the interfaces from the Windows type library at runtime.
        self.api = api
        self.client = client
        self.item_class = item_class
        self.document_condition = client.CreatePropertyCondition(api.UIA_AutomationIdPropertyId, "RootWebArea")
        self.window_condition = client.CreatePropertyCondition(api.UIA_ClassNamePropertyId, "Chrome_WidgetWin_1")
        self.cache = client.CreateCacheRequest()
        self.cache.TreeFilter = client.RawViewCondition
        self.cache.TreeScope = api.TreeScope_Element | api.TreeScope_Descendants
        for property_id in (
            api.UIA_NamePropertyId, api.UIA_ClassNamePropertyId, api.UIA_ValueValuePropertyId,
            api.UIA_IsEnabledPropertyId, api.UIA_IsInvokePatternAvailablePropertyId,
        ):
            self.cache.AddProperty(property_id)

    def windows(self) -> dict[int, Any]:
        from comtypes import COMError  # type: ignore[attr-defined]

        desktop = self.client.GetRootElement()
        windows = desktop.FindAll(self.api.TreeScope_Children, self.window_condition)
        handles: dict[int, Any] = {}
        for window in self._elements(windows):
            try:
                handles[window.CurrentNativeWindowHandle] = window
            except COMError as error:
                if not _element_unavailable(error.hresult):
                    raise
        return handles

    def document(self, window: Any) -> Any:
        return window.FindFirst(self.api.TreeScope_Descendants, self.document_condition)

    def read(self, window: Any) -> Element | None:
        document = self.document(window)
        return self._snapshot(document.BuildUpdatedCache(self.cache)) if document else None

    def close(self, window: Any) -> None:
        window.GetCurrentPattern(self.api.UIA_WindowPatternId).QueryInterface(self.api.IUIAutomationWindowPattern).Close()

    @staticmethod
    def _elements(array: Any) -> Iterator[Any]:
        if array:
            for index in range(array.Length):
                yield array.GetElement(index)

    def _snapshot(self, element: Any) -> Element:
        from comtypes import COMError  # type: ignore[attr-defined]

        class_name = element.CachedClassName
        try:
            return self._snapshot_properties(element, class_name)
        except COMError as error:
            if self.item_class not in class_name.split():
                raise
            return Element(class_name=class_name, read_error=f"Windows UI Automation 读取失败（{error}）")

    def _snapshot_properties(self, element: Any, class_name: str) -> Element:
        value = element.GetCachedPropertyValue(self.api.UIA_ValueValuePropertyId)
        invoke = None
        if element.CachedIsEnabled and element.GetCachedPropertyValue(self.api.UIA_IsInvokePatternAvailablePropertyId):
            def invoke() -> None:
                from comtypes import COMError  # type: ignore[attr-defined]

                try:
                    pattern = element.GetCurrentPattern(self.api.UIA_InvokePatternId)
                    pattern.QueryInterface(self.api.IUIAutomationInvokePattern).Invoke()
                except COMError as error:
                    raise SiteError(f"无法操作浏览器控件（{error}）") from error

        return Element(
            name=element.CachedName.strip(),
            class_name=class_name,
            value=value if isinstance(value, str) else "",
            children=tuple(self._snapshot(child) for child in self._elements(element.GetCachedChildren())),
            invoke=invoke,
        )


@contextmanager
def open_window(url: str, *, stop: Event, item_class: str) -> Iterator[ReadDocument]:
    if sys.platform != "win32":
        raise SiteError("景德镇阳光采购平台采集需要 Windows UI Automation。")
    from comtypes import COMError, CoInitialize, CoUninitialize  # type: ignore[attr-defined]
    from comtypes.client import CreateObject, GetModule

    CoInitialize()  # type: ignore[no-untyped-call]
    try:
        api = GetModule("UIAutomationCore.dll")
        automation = _Automation(api, CreateObject(api.CUIAutomation, interface=api.IUIAutomation), item_class)
        with TemporaryDirectory(prefix="procurement-sunshine-") as directory:
            marker = Path(directory) / "start.html"
            title = f"公告采集 {uuid4().hex}"
            marker.write_text(
                f'<!doctype html><meta charset="utf-8"><title>{title}</title><a href="{escape(url)}">打开公告搜索</a>',
                encoding="utf-8",
            )
            existing = automation.windows()
            Popen(_launch_command(marker))
            deadline = monotonic() + 15
            owned: tuple[int, Any] | None = None
            # The unique local page proves which window we own even in a shared
            # browser process or when the operator opens another window concurrently.
            while owned is None and monotonic() < deadline:
                for handle, candidate in automation.windows().items():
                    if handle in existing:
                        continue
                    try:
                        document = automation.document(candidate)
                        if document and document.CurrentName == title:
                            owned = handle, candidate
                            break
                    except COMError:
                        continue  # A window can disappear between enumeration and inspection.
                if owned is None:
                    sleep(0.2)
            if owned is None:
                raise SiteError("打开浏览器后未能识别新采集窗口，请确认浏览器配置和 Windows 桌面可用。")
            handle, window = owned
            try:
                def read() -> Element | None:
                    try:
                        document: Element | None = automation.read(window)
                    except COMError as error:
                        # Chrome can replace the UIA document during navigation.
                        if not _element_unavailable(error.hresult):
                            raise
                        document = None
                    if document is None and handle not in automation.windows():
                        raise SiteError("公告列表尚未读完，采集窗口已关闭。")
                    return document

                while not stop.is_set():
                    if monotonic() >= deadline:
                        raise SiteError("采集窗口无法打开公告搜索入口。")
                    document = read()
                    link = next((item for item in document.walk() if item.value == url), None) if document else None
                    if link is not None and link.invoke is not None:
                        link.invoke()
                        break
                    stop.wait(0.2)
                yield read
            finally:
                try:
                    automation.close(window)
                except COMError as error:
                    if not _element_unavailable(error.hresult):
                        raise
    except (COMError, OSError) as error:
        raise SiteError(f"Windows UI Automation 无法操作采集窗口（{error}）") from error
    finally:
        CoUninitialize()  # type: ignore[no-untyped-call]
