"""Run intelligent exclusion on a saved desktop initial screening batch."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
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
    interrupted_message = "智能排除已中断"

    def send_if_running(request: Request, timeout: float) -> bytes:
        if stop_event.is_set():
            raise ModelError(interrupted_message)
        return send_model_request(request, timeout)

    def judge(record: SourcedNotice) -> ScreenedNotice:
        title = record.notice.title
        if record.source == jiangxi_procurement.SOURCE and jiangxi_procurement.is_intent_title(title):
            # The Jiangxi source saves these rows only after a project name passes initial screening.
            return ScreenedNotice(record, ScreeningStatus.RETAINED)
        if stop_event.is_set():
            return ScreenedNotice(record, ScreeningStatus.UNDECIDED, interrupted_message)
        try:
            reason = exclusion_reason(title, settings, send_if_running)
        except ModelError as error:
            row = ScreenedNotice(record, ScreeningStatus.UNDECIDED, str(error))
        else:
            row = (ScreenedNotice(record, ScreeningStatus.RETAINED) if reason is None
                   else ScreenedNotice(record, ScreeningStatus.EXCLUDED, reason))
        if stop_event.is_set():
            return ScreenedNotice(record, ScreeningStatus.UNDECIDED, interrupted_message)
        return row

    excluded: list[ScreenedNotice] = []
    retained: list[ScreenedNotice] = []
    with ThreadPoolExecutor(max_workers=MODEL_CONCURRENCY) as executor:
        for row in executor.map(judge, records):
            if row.status is ScreeningStatus.EXCLUDED:
                excluded.append(row)
            else:
                retained.append(row)
                if row.status is ScreeningStatus.UNDECIDED and row.reason != interrupted_message:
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
    status = interrupted_message if interrupted else "智能排除完成"
    report(f"{status} · 排除 {len(excluded)} 条 · 精筛 {len(retained)} 条")
    return ExclusionResult(excluded_path, refined_path, interrupted)
