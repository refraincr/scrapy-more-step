"""Run one collection and export the results and pending reviews."""

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from openpyxl import Workbook

from .heimao import SOURCE, FetchHtml, fetch_html, read_notices
from .keywords import default_keywords, trim_keywords
from .log_messages import LogLevel, LogMessage, SourceProgressMessage
from .model import MODEL_CONCURRENCY, ModelError, ModelSettings, SendModelRequest, refine_title, send_request
from .sources import CollectionSource, MatchesTitle, Notice, PageProgress, SiteError
from .workbooks import (
    COLLECTION_FILENAME_PREFIX, INITIAL_WORKBOOK_SUFFIX, ScreenedNotice, ScreeningStatus, SourcedNotice,
    append_initial_notices, new_workbook_id, write_notice_sheet,
)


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
    failed_sources: tuple[str, ...] = ()
    batch_id: str | None = None

    @property
    def complete(self) -> bool:
        return self.status is CollectionStatus.COMPLETE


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
                        report(SourceProgressMessage(
                            f"{self.source.name} · {self.page_location}（最多 {event.max_pages} 页）",
                            self.source.name,
                        ))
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
        report(LogMessage(
            f"{self.source.name} · 未完成 · {self.page_location} · 已完成 {self.completed_pages} 页{detail} · {reason}",
            LogLevel.ERROR,
        ))


def run_collection(
    settings: CollectionSettings,
    *,
    report: Callable[[str], None],
    fetch: FetchHtml = fetch_html,
    send_model_request: SendModelRequest = send_request,
    sources: Iterable[CollectionSource] | None = None,
    stop: Event | None = None,
    initial_only: bool = False,
    initial_workbook: Path | None = None,
) -> CollectionResult:
    """Collect notices. Desktop runs save keyword matches as an initial batch."""
    model = None if initial_only or initial_workbook is not None else settings.model
    if initial_workbook is None:
        batch_id = new_workbook_id(datetime.now()) if initial_only else None
        settings.output_directory.mkdir(parents=True, exist_ok=True)
    else:
        batch_id = initial_workbook.name.removeprefix(COLLECTION_FILENAME_PREFIX).removesuffix(INITIAL_WORKBOOK_SUFFIX)
    configured_keywords = default_keywords() if settings.keywords is None else trim_keywords(settings.keywords)
    keywords = tuple(word.casefold() for word in configured_keywords)
    excluded_phrases = tuple(phrase.casefold() for phrase in trim_keywords(settings.excluded_phrases))

    def matches_keywords(text: str) -> bool:
        return _matches_keywords(text, keywords, excluded_phrases)

    rows: list[SourcedNotice] = []
    reviews: list[tuple[SourcedNotice, str]] = []
    submitted: list[tuple[SourcedNotice, Future[bool]]] = []
    pending: set[Future[bool]] = set()
    seen: set[tuple[str, str]] = set()
    failed_sources: dict[str, None] = {}
    stop = stop if stop is not None else Event()
    progress: _SourceProgress | None = None
    if sources is None:
        sources = (CollectionSource(SOURCE, lambda: read_notices(fetch, settings.max_pages)),)
    source_iterator = iter(sources)
    with ThreadPoolExecutor(max_workers=MODEL_CONCURRENCY) as executor:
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
                record = SourcedNotice(source.name, notice)
                if model is None:
                    rows.append(record)
                    _report_export_warnings(record, report)
                    continue
                decision = executor.submit(_refine_notice, screening_texts, model, send_model_request)
                submitted.append((record, decision))
                pending.add(decision)
                if len(pending) == MODEL_CONCURRENCY:
                    _, pending = wait(pending, return_when=FIRST_COMPLETED)
            if progress.failed:
                failed_sources[source.name] = None

    for record, decision in submitted:
        try:
            if decision.result():
                rows.append(record)
                _report_export_warnings(record, report)
        except ModelError as error:
            reviews.append((record, str(error)))
    status = ScreeningStatus.KEYWORD_ONLY if model is None else ScreeningStatus.MODEL_APPROVED
    row_count = len(rows)
    if initial_workbook is None:
        output = _save_workbook(settings.output_directory, rows, status, reviews if model is not None else None, batch_id)
    else:
        output = initial_workbook
        try:
            if rows:
                row_count = append_initial_notices(output, rows)
        except PermissionError as error:
            raise RuntimeError(
                f"无法保存初筛工作簿「{output.name}」 · 请关闭可能占用该文件的程序，"
                f"并检查文件和目录的写入权限后重试。 · {error}"
            ) from error
        except Exception as error:
            raise RuntimeError(f"无法保存初筛工作簿「{output.name}」 · {error}") from error
    if reviews:
        report(LogMessage(f"{len(reviews)} 条公告未获得模型结论，已写入「待复核」。", LogLevel.WARNING))
    collection_status = CollectionStatus.PARTIAL if failed_sources else CollectionStatus.COMPLETE
    if stop.is_set():
        collection_status = CollectionStatus.INTERRUPTED
        if progress is None:
            report("采集已中断 · 尚未开始读取公告来源")
        else:
            report(
                f"采集已中断 · {progress.source.name} · {progress.page_location}"
                f" · 已完成 {progress.completed_pages} 页"
            )
    if initial_workbook is None:
        report(f"已导出 {row_count} 条结果（{status}） · {output}")
    else:
        prefix = "采集未完成 · " if collection_status is CollectionStatus.PARTIAL else ""
        report(f"{prefix}已追加 {row_count} 条初筛结果 · {output}")
    return CollectionResult(output, row_count, collection_status, tuple(failed_sources), batch_id)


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


def _report_export_warnings(record: SourcedNotice, report: Callable[[str], None]) -> None:
    for warning in record.notice.export_warnings:
        report(LogMessage(f"{record.source} · {record.notice.title} · {warning} Excel 对应字段留空。",
                          LogLevel.WARNING))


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


def _save_workbook(
    directory: Path, rows: list[SourcedNotice], status: ScreeningStatus,
    reviews: list[tuple[SourcedNotice, str]] | None, batch_id: str | None,
) -> Path:
    workbook = Workbook(iso_dates=True)
    main = workbook["Sheet"]
    main.title = "初筛结果" if batch_id is not None else "采集结果"
    write_notice_sheet(main, (ScreenedNotice(notice, status) for notice in rows))
    if reviews is not None:
        sheet = workbook.create_sheet("待复核")
        write_notice_sheet(
            sheet, (ScreenedNotice(notice, ScreeningStatus.NEEDS_REVIEW, reason) for notice, reason in reviews),
            reason_header="模型失败原因",
        )
    suffix = f"{batch_id}{INITIAL_WORKBOOK_SUFFIX}" if batch_id is not None else f"{new_workbook_id(datetime.now())}.xlsx"
    filename = COLLECTION_FILENAME_PREFIX + suffix
    output = directory / filename
    with TemporaryDirectory(dir=directory) as temporary:
        draft = Path(temporary) / output.name
        workbook.save(draft)
        draft.rename(output)
    return output
