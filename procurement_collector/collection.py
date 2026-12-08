"""Run one collection and export the results and pending reviews."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from .heimao import SOURCE, FetchHtml, Notice, SiteError, fetch_html, read_notices
from .keywords import default_keywords, trim_keywords
from .model import ModelError, ModelSettings, SendModelRequest, refine_title, send_request


class ScreeningStatus(StrEnum):
    KEYWORD_ONLY = "仅初筛"
    MODEL_APPROVED = "模型通过"
    NEEDS_REVIEW = "待复核"


@dataclass(frozen=True)
class CollectionSettings:
    start_date: date
    end_date: date
    max_pages: int
    output_directory: Path
    keywords: tuple[str, ...] | None = None
    model: ModelSettings | None = ModelSettings()

    def __post_init__(self) -> None:
        if self.start_date > self.end_date:
            raise ValueError("开始日期必须早于或等于结束日期")
        if self.max_pages < 1:
            raise ValueError("最多页数必须是正整数")


@dataclass(frozen=True)
class CollectionResult:
    workbook: Path
    row_count: int
    complete: bool


def run_collection(
    settings: CollectionSettings,
    *,
    report: Callable[[str], None],
    fetch: FetchHtml = fetch_html,
    send_model_request: SendModelRequest = send_request,
) -> CollectionResult:
    """The same entry point is used by the desktop and by fixed-input tests."""
    settings.output_directory.mkdir(parents=True, exist_ok=True)
    configured_keywords = default_keywords() if settings.keywords is None else trim_keywords(settings.keywords)
    keywords = tuple(word.casefold() for word in configured_keywords)
    rows: list[Notice] = []
    reviews: list[tuple[Notice, str]] = []
    seen: set[tuple[str, str]] = set()
    complete = True
    try:
        for notice in read_notices(fetch, settings.max_pages, report):
            if isinstance(notice, SiteError):
                report(f"{SOURCE} · 已跳过一条公告 · {notice}")
                complete = False
                continue
            if not settings.start_date <= notice.published <= settings.end_date:
                continue
            key = (SOURCE, notice.link)
            if key in seen or not any(keyword in notice.title.casefold() for keyword in keywords):
                continue
            seen.add(key)
            try:
                if settings.model is None or refine_title(notice.title, settings.model, send_model_request):
                    rows.append(notice)
            except ModelError as error:
                reviews.append((notice, str(error)))
    except SiteError as error:
        report(f"{SOURCE} · {error}")
        complete = False
    status = ScreeningStatus.KEYWORD_ONLY if settings.model is None else ScreeningStatus.MODEL_APPROVED
    output = _save_workbook(settings.output_directory, rows, status, reviews if settings.model is not None else None)
    if reviews:
        report(f"{len(reviews)} 条公告未获得模型结论，已写入「待复核」。")
    report(f"已导出 {len(rows)} 条结果（{status}） · {output}")
    return CollectionResult(output, len(rows), complete)


def _save_workbook(
    directory: Path, rows: list[Notice], status: ScreeningStatus, reviews: list[tuple[Notice, str]] | None,
) -> Path:
    workbook = Workbook(iso_dates=True)
    main = workbook["Sheet"]
    main.title = "采集结果"
    _write_sheet(main, status, ((notice, None) for notice in rows))
    if reviews is not None:
        sheet = workbook.create_sheet("待复核")
        _write_sheet(sheet, ScreeningStatus.NEEDS_REVIEW, reviews)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    output = directory / f"采购公告-{timestamp}-{uuid4().hex[:8]}.xlsx"
    with TemporaryDirectory(dir=directory) as temporary:
        draft = Path(temporary) / output.name
        workbook.save(draft)
        draft.rename(output)
    return output


def _write_sheet(
    sheet: Worksheet, status: ScreeningStatus, rows: Iterable[tuple[Notice, str | None]],
) -> None:
    review = status is ScreeningStatus.NEEDS_REVIEW
    headers: tuple[str, ...] = ("公告标题", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态")
    widths: tuple[int, ...] = (64, 14, 19, 19, 53, 14)
    if review:
        headers += ("模型失败原因",)
        widths += (32,)
    sheet.append(headers)
    for header in sheet[1]:
        header.font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
        header.fill = PatternFill("solid", fgColor="25466B")
    for column, width in zip("ABCDEFG"[:len(widths)], widths, strict=True):
        sheet.column_dimensions[column].width = width

    for notice, reason in rows:
        values = (notice.title, notice.published, SOURCE, notice.category, notice.link, status.value)
        sheet.append((*values, reason) if review else values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            cell.font = Font(name="Microsoft YaHei", size=10)
        sheet.cell(sheet.max_row, 2).number_format = "yyyy-mm-dd"
        link_cell = sheet.cell(sheet.max_row, 5)
        link_cell.hyperlink = notice.link
        link_cell.font = Font(name="Microsoft YaHei", size=10, color="1260A1", underline="single")

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
