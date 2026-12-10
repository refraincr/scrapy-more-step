"""Run intelligent exclusion on a saved desktop initial screening batch."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from openpyxl import Workbook

from .jiangxi_procurement import SOURCE as JIANGXI_PROCUREMENT
from .model import MODEL_CONCURRENCY, ModelError, ModelSettings, SendModelRequest, exclusion_reason, send_request
from .workbooks import ScreeningStatus, SourcedNotice, read_initial_notices, write_notice_sheet


@dataclass(frozen=True)
class ExclusionResult:
    excluded_workbook: Path
    refined_workbook: Path


def run_intelligent_exclusion(
    initial_workbook: Path,
    settings: ModelSettings,
    *,
    report: Callable[[str], None],
    send_model_request: SendModelRequest = send_request,
) -> ExclusionResult:
    """Use the saved initial workbook as the source of truth for the round."""
    if not initial_workbook.name.endswith("-初筛.xlsx"):
        raise ValueError("请选择带有采集批次号的初筛文件。")
    records = read_initial_notices(initial_workbook)

    def judge(record: SourcedNotice) -> tuple[ScreeningStatus, str | None]:
        title = record.notice.title
        if record.source == JIANGXI_PROCUREMENT and "采购意向" in title:
            # The Jiangxi source saves these rows only after a project name passes initial screening.
            return ScreeningStatus.RETAINED, None
        try:
            reason = exclusion_reason(title, settings, send_model_request)
        except ModelError as error:
            return ScreeningStatus.UNDECIDED, str(error)
        if reason is None:
            return ScreeningStatus.RETAINED, None
        return ScreeningStatus.EXCLUDED, reason

    excluded: list[tuple[SourcedNotice, ScreeningStatus, str | None]] = []
    retained: list[tuple[SourcedNotice, ScreeningStatus, str | None]] = []
    with ThreadPoolExecutor(max_workers=MODEL_CONCURRENCY) as executor:
        for record, (status, reason) in zip(records, executor.map(judge, records), strict=True):
            row = (record, status, reason)
            if status is ScreeningStatus.EXCLUDED:
                excluded.append(row)
            else:
                retained.append(row)
                if status is ScreeningStatus.UNDECIDED:
                    report(f"{record.notice.title} · 未完成判断 · {reason}")

    directory = initial_workbook.parent
    batch = initial_workbook.stem.removesuffix("-初筛")
    round_id = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    result = ExclusionResult(
        directory / f"{batch}-{round_id}-排除.xlsx",
        directory / f"{batch}-{round_id}-精筛.xlsx",
    )
    excluded_book = Workbook(iso_dates=True)
    excluded_sheet = excluded_book["Sheet"]
    excluded_sheet.title = "排除结果"
    write_notice_sheet(excluded_sheet, excluded, reason_header="排除理由")
    refined_book = Workbook(iso_dates=True)
    refined_sheet = refined_book["Sheet"]
    refined_sheet.title = "精筛结果"
    write_notice_sheet(refined_sheet, retained)

    with TemporaryDirectory(dir=directory) as temporary:
        excluded_draft = Path(temporary) / result.excluded_workbook.name
        refined_draft = Path(temporary) / result.refined_workbook.name
        excluded_book.save(excluded_draft)
        refined_book.save(refined_draft)
        excluded_draft.rename(result.excluded_workbook)
        try:
            refined_draft.rename(result.refined_workbook)
        except OSError:
            result.excluded_workbook.rename(excluded_draft)
            raise
    report(f"智能排除完成 · 排除 {len(excluded)} 条 · 精筛 {len(retained)} 条")
    return result
