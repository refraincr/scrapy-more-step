"""Store the existing collector's results and per-run status in MySQL."""

import json
import os
from collections.abc import Iterator, Mapping
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

import pymysql
from openpyxl import load_workbook

from procuring_party import Detail, read_detail
from procurement_collector import xindian
from procurement_collector.collection import CollectionResult, CollectionSettings, CollectionStatus
from procurement_collector.workbooks import HEADERS, ScreeningStatus


RUN_STATUS = {
    CollectionStatus.COMPLETE: "complete",
    CollectionStatus.PARTIAL: "partial",
    CollectionStatus.INTERRUPTED: "interrupted",
}

UPSERT_NOTICE = """
    INSERT INTO notices (
        title, published, source, category, detail_url, screening_status, review_reason,
        detail_url_hash, first_run_id, last_run_id, procuring_party_names, detail_failure_reason
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) AS incoming
    ON DUPLICATE KEY UPDATE
        title = incoming.title,
        published = incoming.published,
        category = incoming.category,
        screening_status = incoming.screening_status,
        review_reason = incoming.review_reason,
        procuring_party_names = COALESCE(incoming.procuring_party_names, notices.procuring_party_names),
        detail_failure_reason = incoming.detail_failure_reason,
        last_run_id = incoming.last_run_id
"""


def connect() -> pymysql.Connection:
    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "mysql"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        database=os.environ["MYSQL_DATABASE"],
        user=os.environ["MYSQL_USER"],
        password=os.environ["MYSQL_PASSWORD"],
        charset="utf8mb4",
        binary_prefix=True,
        connect_timeout=10,
        read_timeout=30,
        write_timeout=30,
    )


def ensure_notice_columns() -> None:
    # Serialize upgrades when multiple collectors start on the same existing volume.
    database = os.environ["MYSQL_DATABASE"]
    lock = "notices:" + sha256(database.encode()).hexdigest()[:56]
    columns = {
        "procuring_party_names": "JSON NULL",
        "detail_failure_reason": "TEXT NULL",
    }
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, 30)", (lock,))
        if cursor.fetchone() != (1,):
            raise RuntimeError("无法取得公告表升级锁")
        # Closing the connection releases the named lock, including on DDL failure.
        cursor.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'notices'"
        )
        existing = {row[0] for row in cursor.fetchall()}
        additions = [f"ADD COLUMN {name} {definition}" for name, definition in columns.items() if name not in existing]
        if additions:
            cursor.execute("ALTER TABLE notices " + ", ".join(additions))


def start_run(settings: CollectionSettings, sources: tuple[str, ...]) -> int:
    ensure_notice_columns()
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO collection_runs (
                started_at, start_date, end_date, max_pages, requested_sources, model_enabled, status
            ) VALUES (UTC_TIMESTAMP(6), %s, %s, %s, %s, %s, 'running')
            """,
            (settings.start_date, settings.end_date, settings.max_pages,
             json.dumps(sources, ensure_ascii=False), settings.model is not None),
        )
        run_id = cursor.lastrowid
        connection.commit()
    return run_id


def finish_run(
    run_id: int, result: CollectionResult, *, xindian_links: Mapping[str, str], failed_sources: tuple[str, ...],
) -> tuple[int, int]:
    collected, reviews = read_results(result.workbook, run_id)
    if len(collected) != result.row_count:
        raise ValueError("采集结果数量与导出记录不一致")
    # A consistent key order avoids taking row locks in reverse order on overlapping runs.
    rows = sorted(collected + reviews, key=lambda row: (row.source, row.link_hash))
    details: dict[tuple[str, str], Detail] = {}
    enriched_rows = []
    for row in rows:
        source, link = row.source, row.link
        key = (source, link)
        if key not in details:
            detail_link = xindian_links.get(link, link) if source == xindian.SOURCE else link
            details[key] = read_detail(source, detail_link)
        detail = details[key]
        names = json.dumps(detail.names, ensure_ascii=False) if detail.names else None
        enriched_rows.append((*row, names, detail.failure))

    with connect() as connection, connection.cursor() as cursor:
        cursor.executemany(UPSERT_NOTICE, enriched_rows)
        cursor.execute(
            """
            UPDATE collection_runs
            SET finished_at = UTC_TIMESTAMP(6), status = %s, collected_count = %s,
                review_count = %s, failed_sources = %s
            WHERE id = %s
            """,
            (RUN_STATUS[result.status], len(collected), len(reviews),
             json.dumps(failed_sources, ensure_ascii=False), run_id),
        )
        connection.commit()
    return len(reviews), sum(detail.failure is not None for detail in details.values())


def fail_run(run_id: int, reason: str) -> None:
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE collection_runs
            SET finished_at = UTC_TIMESTAMP(6), status = 'failed', failure_reason = %s
            WHERE id = %s AND status = 'running'
            """,
            (reason, run_id),
        )
        connection.commit()


class NoticeRow(NamedTuple):
    title: str
    published: date
    source: str
    category: str
    link: str
    screening_status: str
    review_reason: str | None
    link_hash: bytes
    first_run_id: int
    last_run_id: int


def read_results(path: Path, run_id: int) -> tuple[list[NoticeRow], list[NoticeRow]]:
    workbook = load_workbook(path, read_only=True)
    try:
        collected = read_sheet(workbook["采集结果"].values, run_id, review=False)
        reviews = []
        if "待复核" in workbook:
            reviews = read_sheet(workbook["待复核"].values, run_id, review=True)
        return collected, reviews
    finally:
        workbook.close()


def read_sheet(rows: Iterator[tuple], run_id: int, *, review: bool) -> list[NoticeRow]:
    headers = (*HEADERS, "模型失败原因") if review else HEADERS
    if next(rows, None) != headers:
        raise ValueError("采集结果字段与入库字段不一致")
    notices = []
    for row in rows:
        title, published, source, category, link, status = row[:6]
        if not isinstance(published, date) or not source or not link:
            raise ValueError("采集结果缺少发布日期、公告来源或详情链接")
        if isinstance(published, datetime):
            published = published.date()
        reason = row[6] if review else None
        link_hash = sha256(link.encode("utf-8")).digest()
        notices.append(NoticeRow(
            title or "", published, source, category or "", link,
            ScreeningStatus(status).value, reason, link_hash, run_id, run_id,
        ))
    return notices
