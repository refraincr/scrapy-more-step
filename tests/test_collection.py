from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openpyxl import load_workbook

from procurement_collector.collection import CollectionSettings, run_collection
from procurement_collector.keywords import load_keywords, save_keywords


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
            ORIGINAL: '<div class="Content"><p>一、项目名称：<span>机房改造</span></p></div>',
        }
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            output = Path(directory)
            result = run_collection(
                CollectionSettings(date(2026, 12, 7), date(2026, 12, 8), 1, output),
                report=messages.append,
                fetch=pages.__getitem__,
            )
            self.assertEqual(list(output.glob("*.xlsx")), [result.workbook])
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values), [
                    ("公告标题", "采购项目名称", "发布日期", "公告来源", "公告类型", "详情链接", "筛选状态"),
                    ("机房改造采购公告", "机房改造", date(2026, 12, 7),
                     "黑猫电子招采", "采购公告", ORIGINAL, "仅初筛"),
                ])
                self.assertEqual(sheet["F2"].hyperlink.target, ORIGINAL)
            finally:
                workbook.close()
        self.assertIn("黑猫电子招采 · 景德镇 · 第 1 页（最多 1 页）", messages)

    def test_filters_each_page_by_publication_date_and_keeps_distinct_projects_and_notices(self) -> None:
        correction = "https://www.hmjtztb.com/fwbggg/101.jhtml"
        results_notice = "https://www.hmjtztb.com/fwjggg/102.jhtml"
        unrelated = "https://www.hmjtztb.com/hwcg/103.jhtml"
        pages = {
            SEARCH: search_page(
                listing("/fwcggg/104.jhtml", "网络过期公告", "2026-12-06", "采购公告")
                + listing("/fwcggg/105.jhtml", "网络将来公告", "2026-12-09", "采购公告")
                + listing(ORIGINAL, "项目采购公告", "2026-12-08", "采购公告"),
                '<a href="search_2.jspx?q=%E6%99%AF%E5%BE%B7%E9%95%87">下一页</a>',
            ),
            SEARCH_PAGE_2: search_page(
                listing("https://www.hmjtztb.com:443/fwcggg/100.jhtml#notice", "项目采购公告",
                        "2026-12-08", "采购公告")
                + listing(correction, "项目更正公告", "2026-12-07", "更正公告")
                + listing(results_notice, "=AI采购结果公告", "2026-12-07", "结果公告")
                + listing(unrelated, "桌椅采购公告", "2026-12-07", "采购公告"),
                '<a href="search_3.jspx?q=%E6%99%AF%E5%BE%B7%E9%95%87">下一页</a>',
            ),
            ORIGINAL: (
                '<div class="Content"><table><tr><td><p>一、项目名称：<b>视频</b><u>监控</u></p>'
                '<div><span>采购项目名称：</span>\n<span>能源托管</span><br>项目编号：2026-1208</div>'
                '<p>项目名称：视频监控</p></td></tr></table>'
                '<p>项目名称：办公桌椅</p></div>'
            ),
            correction: '<div class="Content"><table><tr><th>采购项目名称</th>'
                        '<td>视频监控</td></tr></table></div>',
            results_notice: '<div class="Content"><p>发布结果。</p></div>',
            unrelated: '<div class="Content"><p>项目名称：办公桌椅</p></div>',
        }
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(date(2026, 12, 7), date(2026, 12, 8), 2, Path(directory)),
                report=messages.append,
                fetch=pages.__getitem__,
            )
            self.assertEqual(result.row_count, 4)
            workbook = load_workbook(result.workbook)
            try:
                sheet = workbook["采集结果"]
                self.assertEqual(list(sheet.values)[1:], [
                    ("项目采购公告", "视频监控", date(2026, 12, 8), "黑猫电子招采", "采购公告", ORIGINAL, "仅初筛"),
                    ("项目采购公告", "能源托管", date(2026, 12, 8), "黑猫电子招采", "采购公告", ORIGINAL, "仅初筛"),
                    ("项目更正公告", "视频监控", date(2026, 12, 7), "黑猫电子招采", "更正公告", correction, "仅初筛"),
                    ("=AI采购结果公告", None, date(2026, 12, 7), "黑猫电子招采", "结果公告", results_notice, "仅初筛"),
                ])
                self.assertEqual(sheet["A5"].data_type, "s")
            finally:
                workbook.close()
        self.assertIn("黑猫电子招采 · 景德镇 · 第 2 页（最多 2 页）", messages)

    def test_malformed_listing_keeps_other_notices_and_reports_incomplete_collection(self) -> None:
        pages = {
            SEARCH: search_page(
                '<li><a href="/fwcggg/invalid.jhtml">网络设备采购公告</a></li>'
                + listing(ORIGINAL, "网络改造采购公告", "2026-12-08", "采购公告")
            ),
            ORIGINAL: '<div class="Content"><p>网络改造</p></div>',
        }
        messages: list[str] = []
        with TemporaryDirectory() as directory:
            result = run_collection(
                CollectionSettings(date(2026, 12, 8), date(2026, 12, 8), 1, Path(directory)),
                report=messages.append,
                fetch=pages.__getitem__,
            )
            self.assertFalse(result.complete)
            self.assertEqual(result.row_count, 1)
            self.assertTrue(result.workbook.is_file())
        self.assertTrue(any("发布时间" in message for message in messages))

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
            settings_file = Path(directory) / "settings" / "keywords.txt"

            def collect_titles() -> list[object]:
                result = run_collection(
                    CollectionSettings(published, published, 1, output, keywords=load_keywords(settings_file)),
                    report=messages.append,
                    fetch=pages.__getitem__,
                )
                self.assertTrue(result.complete)
                with closing(load_workbook(result.workbook)) as workbook:
                    return [cell.value for cell in workbook["采集结果"]["A"][1:]]

            defaults = load_keywords(settings_file)
            self.assertIn("机房", defaults)
            self.assertIn("AI", defaults)
            self.assertEqual(collect_titles(), ["机房改造采购公告", "AI采购公告", "AI评估公告"])

            edited = ["ai采购" if word == "AI" else word for word in defaults if word != "机房"]
            edited.append("电子围栏")
            save_keywords(settings_file, "\n".join(edited))
            self.assertEqual(load_keywords(settings_file), tuple(edited))
            self.assertEqual(collect_titles(), ["电子围栏采购公告", "AI采购公告"])

            save_keywords(settings_file, "")
            self.assertEqual(collect_titles(), [])
