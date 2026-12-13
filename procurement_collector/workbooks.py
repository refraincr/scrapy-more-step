"""Read desktop initial results and write formatted screening sheets."""

import ctypes
import sys
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4
from xml.etree.ElementTree import ParseError, fromstring
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.packaging.custom import CustomPropertyList, StringProperty
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from .sources import Notice


HEADERS = ("公告标题", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态")
COLLECTION_FILENAME_PREFIX = "采购公告-"
INITIAL_WORKBOOK_SUFFIX = "-初筛.xlsx"
WORKBOOK_ID_PATTERN = r"\d{8}-\d{6}(?:\.\d{6})?-[a-f0-9]{8}"
_INITIAL_APPEND_LOCK = Lock()


def new_workbook_id(timestamp: datetime, *, include_microseconds: bool = False) -> str:
    timestamp_format = "%Y%m%d-%H%M%S.%f" if include_microseconds else "%Y%m%d-%H%M%S"
    return f"{timestamp:{timestamp_format}}-{uuid4().hex[:8]}"


class ScreeningStatus(StrEnum):
    KEYWORD_ONLY = "仅初筛"
    MODEL_APPROVED = "模型通过"
    NEEDS_REVIEW = "待复核"
    EXCLUDED = "已排除"
    RETAINED = "保留"
    UNDECIDED = "未完成判断"


@dataclass(frozen=True)
class SourcedNotice:
    source: str
    notice: Notice


@dataclass(frozen=True)
class ScreenedNotice:
    record: SourcedNotice
    status: ScreeningStatus
    reason: str | None = None


_REVISION = "ProcurementInitialRevision"


def saved_revision(path: Path) -> str | None:
    """Read just the custom properties. Empty means legacy, None means unreadable."""
    try:
        with ZipFile(path) as archive:
            properties = fromstring(archive.read("docProps/custom.xml"))
    except KeyError:
        return ""
    except (BadZipFile, ParseError, OSError):
        return None
    return next((prop.findtext("{*}lpwstr") for prop in properties if prop.get("name") == _REVISION), "")


def _properties(workbook: Workbook) -> CustomPropertyList[str]:
    # openpyxl 3.1 exposes this attribute, but types-openpyxl omits it.
    properties: CustomPropertyList[str] = workbook.custom_doc_props  # type: ignore[attr-defined]
    return properties


def set_revision(workbook: Workbook, revision: str) -> None:
    properties = _properties(workbook)
    if _REVISION in properties.names:
        del properties[_REVISION]
    properties.append(StringProperty(name=_REVISION, value=revision))


def read_initial_snapshot(path: Path) -> tuple[list[SourcedNotice], str | None]:
    with closing(load_workbook(path, read_only=True)) as workbook:
        if "初筛结果" not in workbook.sheetnames:
            raise ValueError("初筛文件缺少「初筛结果」工作表。")
        revision = next((prop.value for prop in _properties(workbook)
                         if isinstance(prop, StringProperty) and prop.name == _REVISION), None)
        return _initial_notices(workbook["初筛结果"].values), revision


def _initial_notices(values: Iterable[tuple[object, ...]]) -> list[SourcedNotice]:
    records: list[SourcedNotice] = []
    rows = iter(values)
    if next(rows, None) != HEADERS:
        raise ValueError("初筛文件的表头有误。")
    for number, (title, published, source, category, link, status) in enumerate(rows, start=2):
        if not (
            isinstance(title, str) and isinstance(published, date) and isinstance(source, str)
            and (category is None or isinstance(category, str))
            and (link is None or isinstance(link, str))
            and status == ScreeningStatus.KEYWORD_ONLY
        ):
            raise ValueError(f"初筛文件第 {number} 行的公告字段有误。")
        records.append(SourcedNotice(source, Notice(title, published, category or "", link or "")))
    return records


def append_initial_notices(path: Path, records: Iterable[SourcedNotice]) -> int:
    """Keep the selected initial sheet and save any new rows together."""
    with _lock_initial_workbook(path):
        return _append_initial_notices(path, records)


@contextmanager
def _lock_initial_workbook(path: Path) -> Iterator[None]:
    if sys.platform != "win32":
        with _INITIAL_APPEND_LOCK:
            yield
        return

    # The mutex stays held across replacement of the workbook and is released if the process exits.
    digest = sha256(str(path.resolve()).casefold().encode("utf-8")).hexdigest()
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    api.CreateMutexW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    mutex = api.CreateMutexW(None, False, f"Local\\ProcurementCollector-Initial-{digest}")
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = api.WaitForSingleObject(mutex, 30_000)
        if result == 0x102:  # WAIT_TIMEOUT
            raise TimeoutError("另一个补采任务正在保存此初筛工作簿，请稍后重试。")
        if result not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            api.ReleaseMutex(mutex)
    finally:
        api.CloseHandle(mutex)


def _append_initial_notices(path: Path, records: Iterable[SourcedNotice]) -> int:
    original = path.stat()
    with closing(load_workbook(path)) as workbook:
        if "初筛结果" not in workbook.sheetnames:
            raise ValueError("初筛文件缺少「初筛结果」工作表。")
        sheet = workbook["初筛结果"]
        existing = _initial_notices(sheet.values)
        seen = {(record.source, record.notice.link) for record in existing if record.notice.link}
        added = 0
        for record in records:
            link = record.notice.link
            key = (record.source, link)
            if link:
                if key in seen:
                    continue
                seen.add(key)
            _append_notice_row(sheet, ScreenedNotice(record, ScreeningStatus.KEYWORD_ONLY))
            added += 1
        if added:
            set_revision(workbook, uuid4().hex)
            sheet.auto_filter.ref = sheet.dimensions
            workbook.iso_dates = True
            with TemporaryDirectory(dir=path.parent) as directory:
                draft = Path(directory) / path.name
                workbook.save(draft)
                current = path.stat()
                if (current.st_ino, current.st_size, current.st_mtime_ns) != (
                    original.st_ino, original.st_size, original.st_mtime_ns
                ):
                    raise OSError("初筛文件在补采保存期间已被修改，请重新补采。")
                draft.replace(path)
        return added


def write_notice_sheet(
    sheet: Worksheet,
    rows: Iterable[ScreenedNotice],
    *,
    reason_header: str | None = None,
) -> None:
    headers: tuple[str, ...] = HEADERS
    widths: tuple[int, ...] = (64, 14, 19, 19, 53, 14)
    if reason_header is not None:
        headers += (reason_header,)
        widths += (32,)
    sheet.append(headers)
    for header in sheet[1]:
        header.font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
        header.fill = PatternFill("solid", fgColor="25466B")
    for column, width in zip("ABCDEFG"[:len(widths)], widths, strict=True):
        sheet.column_dimensions[column].width = width

    for row in rows:
        _append_notice_row(sheet, row, include_reason=reason_header is not None)

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def _append_notice_row(sheet: Worksheet, row: ScreenedNotice, *, include_reason: bool = False) -> None:
    notice = row.record.notice
    values = (notice.title, notice.published, row.record.source, notice.category, notice.link, row.status.value)
    sheet.append((*values, row.reason) if include_reason else values)
    number = sheet.max_row
    for cell in sheet[number]:
        if isinstance(cell.value, str):
            cell.data_type = "s"
        cell.font = Font(name="Microsoft YaHei", size=10)
    sheet.cell(number, 2).number_format = "yyyy-mm-dd"
    if notice.link:
        link_cell = sheet.cell(number, 5)
        link_cell.hyperlink = notice.link
        link_cell.font = Font(name="Microsoft YaHei", size=10, color="1260A1", underline="single")
