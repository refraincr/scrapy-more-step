from collections.abc import Generator
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase

from openpyxl import load_workbook

from procurement_collector.collection import CollectionSettings, CollectionStatus, run_collection
from procurement_collector.heimao import SOURCE
from procurement_collector.keywords import KeywordSettings, load_keyword_settings, save_keyword_settings, save_keywords
from procurement_collector.sources import CollectionSource, SiteError, SourceEvent


SEARCH = "https://www.hmjtztb.com/search.jspx?q=%E6%99%AF%E5%BE%B7%E9%95%87"
SEARCH_PAGE_2 = "https://www.hmjtztb.com/search_2.jspx?q=%E6%99%AF%E5%BE%B7%E9%95%87"
ORIGINAL = "https://www.hmjtztb.com/fwcggg/100.jhtml"


def search_page(rows: str, next_link: str = '<a disabled="disabled">下一页</a>') -> str:
    return (
        f'<div class="res_list"><div class="List2"><ul>{rows}</ul></div>'
        f'<div class="fenye">共1条记录 1/1页 {next_link}</div></div>'
    )


def listing(link: str, title: str, published: str, category: str) -> str:
    return (
        f'<li><a href="{link}">{title}</a><p>'
        f'<span class="Right10">所属栏目：<span><a>{category}</a></span></span>'
        f'<span class="Gray Right">发布时间：{published}</span></p></li>'
    )


class CollectionTest(TestCase):
    def test_exports_keyword_match_from_heimao_search(self) -> None:
        pages = {
            SEARCH: search_page(listing(ORIGINAL, "机房改造采购公告", "2026-12-07", "采购公告")),
        }
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            output = Path(directory)
            result = run_collection(
                CollectionSettings(date(2026, 12, 7), date(2026, 12, 8), 1, output, model=None),
                report=messages.append,
                fetch=pages.__getitem__,
            )
            self.assertEqual(list(output.glob("*.xlsx")), [result.workbook])
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values), [
                    ("公告标题", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态"),
                    ("机房改造采购公告", date(2026, 12, 7),
                     "黑猫电子招采", "采购公告", ORIGINAL, "仅初筛"),
                ])
                self.assertEqual(sheet["E2"].hyperlink.target, ORIGINAL)
                self.assertEqual(sheet["B2"].number_format, "yyyy-mm-dd")
                self.assertEqual(sheet.auto_filter.ref, "A1:F2")
            finally:
                workbook.close()
        self.assertIn("黑猫电子招采 · 景德镇 · 第 1 页（最多 1 页）", messages)

    def test_filters_search_results_by_date_and_title_without_reading_details(self) -> None:
        correction = "https://www.hmjtztb.com/fwbggg/101.jhtml"
        results_notice = "https://www.hmjtztb.com/fwjggg/102.jhtml"
        unrelated = "https://www.hmjtztb.com/hwcg/103.jhtml"
        pages = {
            SEARCH: search_page(
                listing("/fwcggg/104.jhtml", "网络过期公告", "2026-12-06", "采购公告")
                + listing("/fwcggg/105.jhtml", "网络将来公告", "2026-12-09", "采购公告")
                + listing(ORIGINAL, "视频监控采购公告", "2026-12-08", "采购公告"),
                '<a href="search_2.jspx?q=%E6%99%AF%E5%BE%B7%E9%95%87">下一页</a>',
            ),
            SEARCH_PAGE_2: search_page(
                listing("https://www.hmjtztb.com:443/fwcggg/100.jhtml#notice", "视频监控采购公告",
                        "2026-12-08", "采购公告")
                + listing(correction, "视频监控更正公告", "2026-12-07", "更正公告")
                + listing(results_notice, "=AI南昌项目结果公告", "2026-12-07", "结果公告")
                + listing(unrelated, "采购意向公告", "2026-12-07", "采购意向"),
                '<a href="search_3.jspx?q=%E6%99%AF%E5%BE%B7%E9%95%87">下一页</a>',
            ),
            ORIGINAL: '<div class="Content"><p>项目名称：视频监控</p><p>项目名称：能源托管</p></div>',
            unrelated: '<div class="Content"><p>项目名称：机房改造</p></div>',
        }
        messages: list[str] = []
        requested_urls: list[str] = []

        def fetch(url: str) -> str:
            requested_urls.append(url)
            return pages[url]

        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(date(2026, 12, 7), date(2026, 12, 8), 2, Path(directory), model=None),
                report=messages.append,
                fetch=fetch,
            )
            self.assertEqual(requested_urls, [SEARCH, SEARCH_PAGE_2])
            self.assertTrue(result.complete)
            self.assertEqual(result.row_count, 3)
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values)[1:], [
                    ("视频监控采购公告", date(2026, 12, 8), "黑猫电子招采", "采购公告", ORIGINAL, "仅初筛"),
                    ("视频监控更正公告", date(2026, 12, 7), "黑猫电子招采", "更正公告", correction, "仅初筛"),
                    ("=AI南昌项目结果公告", date(2026, 12, 7), "黑猫电子招采", "结果公告", results_notice, "仅初筛"),
                ])
                self.assertEqual(sheet["A4"].data_type, "s")
            finally:
                workbook.close()
        self.assertIn("黑猫电子招采 · 景德镇 · 第 2 页（最多 2 页）", messages)

    def test_malformed_listing_keeps_other_notices_and_reports_incomplete_collection(self) -> None:
        pages = {
            SEARCH: search_page(
                '<li><a href="/fwcggg/invalid.jhtml">网络设备采购公告</a></li>'
                + listing(ORIGINAL, "网络改造采购公告", "2026-12-08", "采购公告")
            ),
        }
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(date(2026, 12, 8), date(2026, 12, 8), 1, Path(directory), model=None),
                report=messages.append,
                fetch=pages.__getitem__,
            )
            self.assertFalse(result.complete)
            self.assertEqual(result.failed_sources, (SOURCE,))
            self.assertEqual(result.row_count, 1)
            self.assertTrue(result.workbook.is_file())
        self.assertTrue(any("发布时间" in message for message in messages))

    def test_interruption_keeps_failures_already_reported_by_sources(self) -> None:
        stop = Event()
        published = date(2026, 12, 8)

        def read_malformed_records() -> Generator[SourceEvent, None, None]:
            yield SiteError("公告缺少标题")
            yield SiteError("公告缺少发布时间")

        def read_interrupted() -> Generator[SourceEvent, None, None]:
            stop.set()
            yield from ()

        sources = (
            CollectionSource("已出错的站点", read_malformed_records),
            CollectionSource("被中断的站点", read_interrupted),
        )
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(published, published, 1, Path(directory), model=None),
                report=lambda _message: None,
                sources=sources,
                stop=stop,
            )
            self.assertTrue(result.workbook.is_file())
        self.assertEqual(result.status, CollectionStatus.INTERRUPTED)
        self.assertEqual(result.failed_sources, ("已出错的站点",))

    def test_saved_keyword_edits_change_excel_for_the_same_search_results(self) -> None:
        titles = ("机房改造采购公告", "电子围栏采购公告", "AI采购公告", "AI评估公告")
        notices = {
            f"https://www.hmjtztb.com/fwcggg/{number}.jhtml": title
            for number, title in enumerate(titles, start=100)
        }
        pages = {
            SEARCH: search_page("".join(
                listing(url, title, "2026-12-07", "采购公告") for url, title in notices.items()
            )),
            **dict.fromkeys(notices, '<div class="Content"><p>公告正文</p></div>'),
        }
        published = date(2026, 12, 7)
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            output = Path(directory) / "exports"
            settings_file = Path(directory) / "settings" / "keywords.json"

            def collect_titles() -> list[object]:
                settings = load_keyword_settings(settings_file)
                result = run_collection(
                    CollectionSettings(published, published, 1, output, keywords=settings.included,
                                       excluded_phrases=settings.excluded_phrases, model=None),
                    report=messages.append,
                    fetch=pages.__getitem__,
                )
                self.assertTrue(result.complete)
                with closing(load_workbook(result.workbook)) as workbook:
                    return [cell.value for cell in workbook["采集结果"]["A"][1:]]

            settings = load_keyword_settings(settings_file)
            defaults = settings.included
            self.assertIn("机房", defaults)
            self.assertIn("AI", defaults)
            self.assertEqual(settings.excluded_phrases, ())
            self.assertEqual(collect_titles(), ["机房改造采购公告", "AI采购公告", "AI评估公告"])

            edited = ["ai采购" if word == "AI" else word for word in defaults if word != "机房"]
            edited.append("电子围栏")
            legacy_file = settings_file.with_suffix(".txt")
            save_keywords(legacy_file, "\n".join(edited))
            self.assertEqual(load_keyword_settings(settings_file), KeywordSettings(tuple(edited)))
            self.assertEqual(collect_titles(), ["电子围栏采购公告", "AI采购公告"])

            save_keywords(legacy_file, "")
            self.assertEqual(collect_titles(), [])

            saved = KeywordSettings(tuple(edited), ("AI采购",))
            save_keyword_settings(settings_file, saved)
            self.assertEqual(load_keyword_settings(settings_file), saved)
            self.assertEqual(collect_titles(), ["电子围栏采购公告"])

            save_keyword_settings(settings_file, KeywordSettings(()))
            self.assertEqual(collect_titles(), [])

    def test_excluded_phrases_ignore_only_fully_contained_keyword_hits(self) -> None:
        excluded = ("教室设备采购", "教室设备评估", "AI课程", "甲乙甲")
        skipped = ("教室设备采购公告", "教室设备采购及教室设备评估公告", "ai课程公告", "甲乙甲乙甲公告")
        kept = ("教室设备采购及监控公告", "教室设备采购及设备维保公告", "教室设备采购意向", "AI课程及AI应用公告")
        search = search_page("".join(
            listing(f"/fwcggg/{number}.jhtml", title, "2026-12-07", "采购公告")
            for number, title in enumerate(skipped + kept, start=100)
        ))

        published = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(published, published, 1, Path(directory), keywords=(
                    "设备", "监控", "采购意向", "ai", "乙甲",
                ), excluded_phrases=excluded, model=None),
                report=lambda message: None,
                fetch={SEARCH: search}.__getitem__,
            )
            self.assertTrue(result.complete)
            self.assertEqual(result.row_count, len(kept))
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual([cell.value for cell in workbook["采集结果"]["A"][1:]], list(kept))
