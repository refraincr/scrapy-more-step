"""Read desktop initial results and write formatted screening sheets."""

from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from .sources import Notice


HEADERS = ("公告标题", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态")
COLLECTION_FILENAME_PREFIX = "采购公告-"
INITIAL_WORKBOOK_SUFFIX = "-初筛.xlsx"
WORKBOOK_ID_PATTERN = r"\d{8}-\d{6}(?:\.\d{6})?-[a-f0-9]{8}"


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


def read_initial_notices(path: Path) -> list[SourcedNotice]:
    records: list[SourcedNotice] = []
    with closing(load_workbook(path, read_only=True)) as workbook:
        if "初筛结果" not in workbook.sheetnames:
            raise ValueError("初筛文件缺少「初筛结果」工作表。")
        rows = iter(workbook["初筛结果"].values)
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
        notice = row.record.notice
        values = (notice.title, notice.published, row.record.source, notice.category, notice.link, row.status.value)
        sheet.append((*values, row.reason) if reason_header is not None else values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            cell.font = Font(name="Microsoft YaHei", size=10)
        sheet.cell(sheet.max_row, 2).number_format = "yyyy-mm-dd"
        if notice.link:
            link_cell = sheet.cell(sheet.max_row, 5)
            link_cell.hyperlink = notice.link
            link_cell.font = Font(name="Microsoft YaHei", size=10, color="1260A1", underline="single")

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
