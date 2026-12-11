"""Run one procurement collection without the desktop interface."""

import os
import signal
import sys
from datetime import date, datetime, timedelta, timezone
from functools import partial
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import FrameType
from urllib.request import Request

from pymysql import MySQLError

import mysql_store
from procuring_party import emall_opener, read_xindian_search
from procurement_collector import heimao, intermediary, jiangxi_bidding, jiangxi_emall, xindian
from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.keywords import trim_keywords
from procurement_collector.model import DEFAULT_BASE_URL, DEFAULT_MODEL, ModelSettings
from procurement_collector.sources import CollectionSource


SOURCE_IDS = ("heimao", "xindian", "intermediary", "jiangxi_bidding", "jiangxi_emall")
CHINA_TIME = timezone(timedelta(hours=8))


def emall_source(start: date, end: date, max_pages: int) -> CollectionSource:
    def send(request: Request) -> str:
        if request.full_url != jiangxi_emall.RESULTS_URL:
            raise ValueError("江西省政府采购电子卖场列表请求地址无效")
        with emall_opener().open(request, timeout=15) as response:
            return response.read().decode(response.headers.get_content_charset() or "utf-8")

    return jiangxi_emall.source(start, end, max_pages, send=send)


def positive_int(name: str, default: str) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError as error:
        raise ValueError(f"{name} 必须是正整数") from error
    if value < 1:
        raise ValueError(f"{name} 必须是正整数")
    return value


def configured_date(name: str) -> date | None:
    value = os.environ.get(name, "").strip()
    if value:
        try:
            return date.fromisoformat(value)
        except ValueError as error:
            raise ValueError(f"{name} 必须使用 YYYY-MM-DD 格式") from error
    return None


def load_settings(output_directory: Path) -> CollectionSettings:
    end = configured_date("COLLECT_END_DATE") or datetime.now(CHINA_TIME).date()
    start = configured_date("COLLECT_START_DATE")
    if start is None:
        start = end - timedelta(days=positive_int("COLLECT_LOOKBACK_DAYS", "30") - 1)

    model_enabled = os.environ.get("COLLECT_MODEL_ENABLED", "false").strip().lower()
    if model_enabled not in ("true", "false"):
        raise ValueError("COLLECT_MODEL_ENABLED 必须为 true 或 false")
    model = None
    if model_enabled == "true":
        api_key = os.environ.get("COLLECT_MODEL_API_KEY", "").strip()
        if not api_key:
            raise ValueError("开启模型精筛后必须设置 COLLECT_MODEL_API_KEY")
        model = ModelSettings(
            base_url=os.environ.get("COLLECT_MODEL_BASE_URL", "").strip() or DEFAULT_BASE_URL,
            model_name=os.environ.get("COLLECT_MODEL_NAME", "").strip() or DEFAULT_MODEL,
            api_key=api_key,
        )

    keywords = trim_keywords(os.environ.get("COLLECT_KEYWORDS", "").split("、"))
    excluded = trim_keywords(os.environ.get("COLLECT_EXCLUDED_PHRASES", "").split("、"))
    return CollectionSettings(
        start, end, positive_int("COLLECT_MAX_PAGES", "10"), output_directory,
        keywords=keywords or None, excluded_phrases=excluded, model=model,
    )


def configured_sources(
    settings: CollectionSettings, stop: Event, xindian_links: dict[str, str],
) -> list[CollectionSource]:
    intermediary_options = {"stop": stop} if "stop" in signature(intermediary.source).parameters else {}
    builders = {
        "heimao": lambda _start, _end, pages: CollectionSource(
            heimao.SOURCE, lambda: heimao.read_notices(heimao.fetch_html, pages),
        ),
        "xindian": lambda start, _end, pages: xindian.source(
            start, pages, send=partial(read_xindian_search, detail_links=xindian_links),
        ),
        "intermediary": partial(intermediary.source, **intermediary_options),
        "jiangxi_bidding": jiangxi_bidding.source,
        "jiangxi_emall": emall_source,
    }
    values = os.environ.get("COLLECT_SOURCES", ",".join(SOURCE_IDS)).split(",")
    source_ids = tuple(dict.fromkeys(trim_keywords(values)))
    if not source_ids or any(source_id not in builders for source_id in source_ids):
        raise ValueError(f"COLLECT_SOURCES 必须从以下公告来源选择 · {', '.join(SOURCE_IDS)}")
    return [builders[source_id](settings.start_date, settings.end_date, settings.max_pages)
            for source_id in source_ids]


def run(stop: Event) -> int:
    with TemporaryDirectory(prefix="procurement-collector-") as directory:
        settings = load_settings(Path(directory))
        xindian_links: dict[str, str] = {}
        sources = configured_sources(settings, stop, xindian_links)
        run_id = mysql_store.start_run(settings, tuple(source.name for source in sources))
        print(f"采集批次 {run_id} · {settings.start_date} 至 {settings.end_date}")
        # Older shared collectors expose source failures only through their report.
        reported_failures: dict[str, None] = {}
        source_names = {source.name for source in sources}

        def report(message: str) -> None:
            print(message)
            source, _, text = str(message).partition(" · 未完成 · ")
            if text and source in source_names:
                reported_failures[source] = None

        try:
            result = run_collection(settings, report=report, sources=sources, stop=stop)
            failed_sources = getattr(result, "failed_sources", tuple(reported_failures))
            review_count, detail_failure_count = mysql_store.finish_run(
                run_id, result, xindian_links=xindian_links, failed_sources=failed_sources,
            )
        except Exception as error:
            try:
                mysql_store.fail_run(run_id, str(error))
            except MySQLError as db_error:
                print(f"无法记录采集批次 {run_id} 的失败状态 · {db_error}", file=sys.stderr)
            raise
    print(
        f"采集批次 {run_id} · {result.status.value} · 已入库 {result.row_count} 条结果、"
        f"{review_count} 条待复核 · 详情读取失败 {detail_failure_count} 条"
    )
    if result.status is CollectionStatus.INTERRUPTED:
        return 130
    return 0 if result.complete else 2


def main() -> int:
    stop = Event()

    def request_stop(_signal_number: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        return run(stop)
    except Exception as error:
        print(f"采集失败 · {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
