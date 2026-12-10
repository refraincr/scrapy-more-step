"""Run one collection and export the results and pending reviews."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from .heimao import SOURCE, FetchHtml, fetch_html, read_notices
from .keywords import default_keywords, trim_keywords
from .model import ModelError, ModelSettings, SendModelRequest, refine_title, send_request
from .sources import CollectionSource, MatchesTitle, Notice, PageProgress, SiteError


class ScreeningStatus(StrEnum):
    KEYWORD_ONLY = "仅初筛"
    MODEL_APPROVED = "模型通过"
    NEEDS_REVIEW = "待复核"


class CollectionStatus(StrEnum):
    COMPLETE = "完成"
    PARTIAL = "部分站点未完成"
    INTERRUPTED = "中断"


@dataclass(frozen=True)
class CollectionSettings:
    start_date: date
    end_date: date
    max_pages: int
    output_directory: Path
    keywords: tuple[str, ...] | None = None
    model: ModelSettings | None = ModelSettings()
    excluded_phrases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.start_date > self.end_date:
            raise ValueError("开始日期必须早于或等于结束日期")
        if self.max_pages < 1:
            raise ValueError("最多页数必须是正整数")


@dataclass(frozen=True)
class CollectionResult:
    workbook: Path
    row_count: int
    status: CollectionStatus
    batch_id: str | None = None

    @property
    def complete(self) -> bool:
        return self.status is CollectionStatus.COMPLETE


@dataclass(frozen=True)
class _SourcedNotice:
    source: str
    notice: Notice


@dataclass
class _SourceProgress:
    source: CollectionSource
    page: PageProgress | None = None
    completed_pages: int = 0
    failed: bool = False

    @property
    def page_location(self) -> str:
        if self.page is None:
            return "尚未开始读取页面"
        return f"{self.page.query} · 第 {self.page.number} 页"

    def read(
        self, report: Callable[[str], None], stop: Event, matches_title: MatchesTitle,
    ) -> Iterator[Notice]:
        try:
            read_matching = self.source.read_matching
            events = self.source.read() if read_matching is None else read_matching(matches_title)
        except Exception as error:
            self._report_failure(error, report)
            return
        try:
            while not stop.is_set():
                try:
                    event = next(events)
                except StopIteration:
                    return
                except Exception as error:
                    self._report_failure(error, report)
                    return
                if stop.is_set():
                    return
                if isinstance(event, PageProgress):
                    self.page = event
                    if event.finished:
                        self.completed_pages += 1
                    else:
                        report(f"{self.source.name} · {self.page_location}（最多 {event.max_pages} 页）")
                elif isinstance(event, SiteError):
                    self._report_failure(event, report, " · 已跳过一条公告")
                else:
                    yield event
        finally:
            try:
                events.close()
            except Exception as error:
                self._report_failure(error, report, " · 关闭站点读取失败")

    def _report_failure(self, error: Exception, report: Callable[[str], None], detail: str = "") -> None:
        self.failed = True
        reason = str(error) or type(error).__name__
        report(
            f"{self.source.name} · 未完成 · {self.page_location} · 已完成 {self.completed_pages} 页{detail} · {reason}"
        )


def run_collection(
    settings: CollectionSettings,
    *,
    report: Callable[[str], None],
    fetch: FetchHtml = fetch_html,
    send_model_request: SendModelRequest = send_request,
    sources: Iterable[CollectionSource] | None = None,
    stop: Event | None = None,
    initial_only: bool = False,
) -> CollectionResult:
    """Collect notices. Desktop runs save keyword matches as an initial batch."""
    model = None if initial_only else settings.model
    batch_id = _new_batch_id() if initial_only else None
    settings.output_directory.mkdir(parents=True, exist_ok=True)
    configured_keywords = default_keywords() if settings.keywords is None else trim_keywords(settings.keywords)
    keywords = tuple(word.casefold() for word in configured_keywords)
    excluded_phrases = tuple(phrase.casefold() for phrase in trim_keywords(settings.excluded_phrases))

    def matches_keywords(text: str) -> bool:
        return _matches_keywords(text, keywords, excluded_phrases)

    rows: list[_SourcedNotice] = []
    reviews: list[tuple[_SourcedNotice, str]] = []
    seen: set[tuple[str, str]] = set()
    collection_status = CollectionStatus.COMPLETE
    stop = stop if stop is not None else Event()
    progress: _SourceProgress | None = None
    if sources is None:
        sources = (CollectionSource(SOURCE, lambda: read_notices(fetch, settings.max_pages)),)
    source_iterator = iter(sources)
    while not stop.is_set():
        source = next(source_iterator, None)
        if source is None or stop.is_set():
            break
        progress = _SourceProgress(source)
        for notice in progress.read(report, stop, matches_keywords):
            if not settings.start_date <= notice.published <= settings.end_date:
                continue
            key = (source.name, notice.link)
            screening_texts = tuple(
                text for text in (notice.project_names or (notice.title,)) if matches_keywords(text)
            )
            if not screening_texts or (notice.link and key in seen):
                continue
            if notice.link:
                seen.add(key)
            record = _SourcedNotice(source.name, notice)
            try:
                if model is None or _refine_notice(screening_texts, model, send_model_request):
                    rows.append(record)
                    _report_export_warnings(record, report)
            except ModelError as error:
                reviews.append((record, str(error)))
        if progress.failed:
            collection_status = CollectionStatus.PARTIAL
    status = ScreeningStatus.KEYWORD_ONLY if model is None else ScreeningStatus.MODEL_APPROVED
    output = _save_workbook(settings.output_directory, rows, status, reviews if model is not None else None, batch_id)
    if reviews:
        report(f"{len(reviews)} 条公告未获得模型结论，已写入「待复核」。")
    if stop.is_set():
        collection_status = CollectionStatus.INTERRUPTED
        if progress is None:
            report("采集已中断 · 尚未开始读取公告来源")
        else:
            report(
                f"采集已中断 · {progress.source.name} · {progress.page_location}"
                f" · 已完成 {progress.completed_pages} 页"
            )
    report(f"已导出 {len(rows)} 条结果（{status}） · {output}")
    return CollectionResult(output, len(rows), collection_status, batch_id)


def _refine_notice(
    screening_texts: tuple[str, ...], settings: ModelSettings, send: SendModelRequest,
) -> bool:
    failure = None
    for text in screening_texts:
        try:
            if refine_title(text, settings, send):
                return True
        except ModelError as error:
            if failure is None:
                failure = error
    if failure is not None:
        raise failure
    return False


def _report_export_warnings(record: _SourcedNotice, report: Callable[[str], None]) -> None:
    for warning in record.notice.export_warnings:
        report(f"{record.source} · {record.notice.title} · {warning} Excel 对应字段留空。")


def _matches_keywords(text: str, keywords: tuple[str, ...], excluded_phrases: tuple[str, ...]) -> bool:
    text = text.casefold()
    excluded_spans = [span for phrase in excluded_phrases for span in _match_spans(text, phrase)]
    for keyword in keywords:
        for start, end in _match_spans(text, keyword):
            if not any(left <= start and end <= right for left, right in excluded_spans):
                return True
    return False


def _match_spans(text: str, term: str) -> Iterator[tuple[int, int]]:
    start = text.find(term)
    while start != -1:
        yield start, start + len(term)
        start = text.find(term, start + 1)


def _new_batch_id() -> str:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{timestamp}-{uuid4().hex[:8]}"


def _save_workbook(
    directory: Path, rows: list[_SourcedNotice], status: ScreeningStatus,
    reviews: list[tuple[_SourcedNotice, str]] | None, batch_id: str | None,
) -> Path:
    workbook = Workbook(iso_dates=True)
    main = workbook["Sheet"]
    main.title = "初筛结果" if batch_id is not None else "采集结果"
    _write_sheet(main, status, ((notice, None) for notice in rows))
    if reviews is not None:
        sheet = workbook.create_sheet("待复核")
        _write_sheet(sheet, ScreeningStatus.NEEDS_REVIEW, reviews)
    filename = f"采购公告-{batch_id}-初筛.xlsx" if batch_id is not None else f"采购公告-{_new_batch_id()}.xlsx"
    output = directory / filename
    with TemporaryDirectory(dir=directory) as temporary:
        draft = Path(temporary) / output.name
        workbook.save(draft)
        draft.rename(output)
    return output


def _write_sheet(
    sheet: Worksheet, status: ScreeningStatus, rows: Iterable[tuple[_SourcedNotice, str | None]],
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

    for record, reason in rows:
        notice = record.notice
        values = (notice.title, notice.published, record.source, notice.category, notice.link, status.value)
        sheet.append((*values, reason) if review else values)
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
