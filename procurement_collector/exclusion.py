"""Run intelligent exclusion on a saved desktop initial screening batch."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from re import compile, escape
from tempfile import TemporaryDirectory
from threading import Event
from urllib.request import Request
from uuid import uuid4

from openpyxl import Workbook

from . import jiangxi_procurement
from .model import MODEL_CONCURRENCY, ModelError, ModelSettings, SendModelRequest, exclusion_reason, send_request
from .workbooks import ScreenedNotice, ScreeningStatus, SourcedNotice, read_initial_notices, write_notice_sheet


@dataclass(frozen=True)
class ExclusionResult:
    excluded_workbook: Path
    refined_workbook: Path
    interrupted: bool = False


_RUN_ID = r"\d{8}-\d{6}-[a-f0-9]{8}"
_INITIAL_FILENAME = compile(rf"采购公告-({_RUN_ID})-初筛\.xlsx")


def saved_initial_batches(directory: Path) -> dict[str, Path]:
    """List desktop batches in the output folder, newest first."""
    batches = {}
    for workbook in directory.glob("采购公告-*-初筛.xlsx"):
        match = _INITIAL_FILENAME.fullmatch(workbook.name)
        if match and workbook.is_file():
            batches[match[1]] = workbook
    return dict(sorted(batches.items(), key=lambda item: _run_sort_key(item[0], item[1]), reverse=True))


def saved_exclusion_rounds(initial_workbook: Path) -> dict[str, ExclusionResult]:
    """List complete exclusion/refinement pairs for this batch, newest first."""
    batch = initial_workbook.stem.removesuffix("-初筛")
    filename = compile(rf"{escape(batch)}-({_RUN_ID})-精筛\.xlsx")
    rounds = {}
    for refined in initial_workbook.parent.glob("采购公告-*-精筛.xlsx"):
        match = filename.fullmatch(refined.name)
        if match and refined.is_file():
            excluded = refined.with_name(f"{batch}-{match[1]}-排除.xlsx")
            if excluded.is_file():
                rounds[match[1]] = ExclusionResult(excluded, refined)
    return dict(sorted(rounds.items(), key=lambda item: _run_sort_key(item[0], item[1].refined_workbook), reverse=True))


def _run_sort_key(run_id: str, workbook: Path) -> tuple[str, int, str]:
    # File timestamps break ties between IDs generated in the same second.
    return run_id[:15], workbook.stat().st_mtime_ns, run_id


def run_intelligent_exclusion(
    initial_workbook: Path,
    settings: ModelSettings,
    *,
    report: Callable[[str], None],
    send_model_request: SendModelRequest = send_request,
    stop: Event | None = None,
) -> ExclusionResult:
    """Use the saved initial workbook as the source of truth for the round."""
    if not initial_workbook.name.endswith("-初筛.xlsx"):
        raise ValueError("请选择带有采集批次号的初筛文件。")
    records = read_initial_notices(initial_workbook)
    stop_event = stop if stop is not None else Event()

    def send_if_running(request: Request, timeout: float) -> bytes:
        # Passing this check admits the request as in flight.
        if stop_event.is_set():
            raise ModelError("智能排除已中断")
        return send_model_request(request, timeout)

    def judge(record: SourcedNotice) -> ScreenedNotice:
        title = record.notice.title
        if record.source == jiangxi_procurement.SOURCE and jiangxi_procurement.is_intent_title(title):
            # The Jiangxi source saves these rows only after a project name passes initial screening.
            return ScreenedNotice(record, ScreeningStatus.RETAINED)
        if stop_event.is_set():
            return ScreenedNotice(record, ScreeningStatus.UNDECIDED)
        try:
            reason = exclusion_reason(title, settings, send_if_running)
        except ModelError as error:
            return ScreenedNotice(record, ScreeningStatus.UNDECIDED, None if stop_event.is_set() else str(error))
        # Commit the parsed decision only while the round is still running.
        if stop_event.is_set():
            return ScreenedNotice(record, ScreeningStatus.UNDECIDED)
        if reason is None:
            return ScreenedNotice(record, ScreeningStatus.RETAINED)
        return ScreenedNotice(record, ScreeningStatus.EXCLUDED, reason)

    excluded: list[ScreenedNotice] = []
    retained: list[ScreenedNotice] = []
    with ThreadPoolExecutor(max_workers=MODEL_CONCURRENCY) as executor:
        for row in executor.map(judge, records):
            if row.status is ScreeningStatus.EXCLUDED:
                excluded.append(row)
            else:
                retained.append(row)
                if row.status is ScreeningStatus.UNDECIDED and row.reason is not None:
                    report(f"{row.record.notice.title} · 未完成判断 · {row.reason}")

    directory = initial_workbook.parent
    batch = initial_workbook.stem.removesuffix("-初筛")
    round_id = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    excluded_path = directory / f"{batch}-{round_id}-排除.xlsx"
    refined_path = directory / f"{batch}-{round_id}-精筛.xlsx"
    excluded_book = Workbook(iso_dates=True)
    excluded_sheet = excluded_book["Sheet"]
    excluded_sheet.title = "排除结果"
    write_notice_sheet(excluded_sheet, excluded, reason_header="排除理由")
    refined_book = Workbook(iso_dates=True)
    refined_sheet = refined_book["Sheet"]
    refined_sheet.title = "精筛结果"
    write_notice_sheet(refined_sheet, retained)

    with TemporaryDirectory(dir=directory) as temporary:
        excluded_draft = Path(temporary) / excluded_path.name
        refined_draft = Path(temporary) / refined_path.name
        excluded_book.save(excluded_draft)
        refined_book.save(refined_draft)
        excluded_draft.rename(excluded_path)
        try:
            refined_draft.rename(refined_path)
        except OSError:
            excluded_path.rename(excluded_draft)
            raise
    interrupted = stop_event.is_set()
    report(f"本轮结果已保存 · 排除 {len(excluded)} 条 · 精筛 {len(retained)} 条")
    return ExclusionResult(excluded_path, refined_path, interrupted)
