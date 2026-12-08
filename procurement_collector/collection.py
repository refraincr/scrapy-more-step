"""Run one collection and write its keyword-screened results."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .heimao import SOURCE, FetchHtml, Notice, SiteError, fetch_html, read_notices, read_project_names
from .keywords import default_keywords, trim_keywords


@dataclass(frozen=True)
class CollectionSettings:
    start_date: date
    end_date: date
    max_pages: int
    output_directory: Path
    keywords: tuple[str, ...] | None = None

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
) -> CollectionResult:
    """The same entry point is used by the desktop and by fixed-input tests."""
    settings.output_directory.mkdir(parents=True, exist_ok=True)
    configured_keywords = default_keywords() if settings.keywords is None else trim_keywords(settings.keywords)
    keywords = tuple(word.casefold() for word in configured_keywords)
    rows: list[tuple[Notice, str | None]] = []
    seen: set[tuple[str, str, str | None]] = set()
    projects_by_link: dict[str, tuple[str, ...]] = {}
    complete = True
    try:
        for notice in read_notices(fetch, settings.max_pages, report):
            if isinstance(notice, SiteError):
                report(f"{SOURCE} · 已跳过一条公告 · {notice}")
                complete = False
                continue
            if not settings.start_date <= notice.published <= settings.end_date:
                continue
            if notice.link not in projects_by_link:
                try:
                    projects_by_link[notice.link] = read_project_names(fetch, notice.link)
                except SiteError as error:
                    report(f"{SOURCE} · {error}")
                    projects_by_link[notice.link] = ()
                    complete = False
            title = notice.title.casefold()
            for project in projects_by_link[notice.link] or (None,):
                name = (project or "").casefold()
                key = (SOURCE, notice.link, project)
                if key not in seen and any(keyword in title or keyword in name for keyword in keywords):
                    seen.add(key)
                    rows.append((notice, project))
    except SiteError as error:
        report(f"{SOURCE} · {error}")
        complete = False
    output = _save_workbook(settings.output_directory, rows)
    report(f"已导出 {len(rows)} 条结果 · {output}")
    return CollectionResult(output, len(rows), complete)


def _save_workbook(directory: Path, rows: list[tuple[Notice, str | None]]) -> Path:
    workbook = Workbook(iso_dates=True)
    sheet = workbook.create_sheet("采集结果", 0)
    workbook.remove(workbook["Sheet"])
    sheet.append(("公告标题", "采购项目名称", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态"))
    for header in sheet[1]:
        header.font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
        header.fill = PatternFill("solid", fgColor="25466B")
    for column, width in zip("ABCDEFG", (64, 50, 14, 19, 19, 53, 14), strict=True):
        sheet.column_dimensions[column].width = width

    for notice, project in rows:
        sheet.append((notice.title, project, notice.published, SOURCE, notice.category, notice.link, "仅初筛"))
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            cell.font = Font(name="Microsoft YaHei", size=10)
        sheet.cell(sheet.max_row, 3).number_format = "yyyy-mm-dd"
        link_cell = sheet.cell(sheet.max_row, 6)
        link_cell.hyperlink = notice.link
        link_cell.font = Font(name="Microsoft YaHei", size=10, color="1260A1", underline="single")

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    output = directory / f"采购公告-{timestamp}-{uuid4().hex[:8]}.xlsx"
    with TemporaryDirectory(dir=directory) as temporary:
        draft = Path(temporary) / output.name
        workbook.save(draft)
        draft.rename(output)
    return output
