from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openpyxl import load_workbook

from procurement_collector.collection import CollectionSettings, run_collection
from procurement_collector.keywords import load_keywords, save_keywords


class KeywordSettingsTest(TestCase):
    def test_saved_edits_change_the_excel_export_for_the_same_search_results(self) -> None:
        search_url = "https://www.hmjtztb.com/search.jspx?q=%E6%99%AF%E5%BE%B7%E9%95%87"
        titles = ("机房改造采购公告", "电子围栏采购公告", "AI采购公告", "AI评估公告")
        notices = {
            f"https://www.hmjtztb.com/fwcggg/{number}.jhtml": title
            for number, title in enumerate(titles, start=100)
        }
        rows = "".join(
            f'<li><a href="{url}">{title}</a><p>'
            '<span>所属栏目：<span><a>采购公告</a></span></span>'
            '<span>发布时间：2026-12-07</span></p></li>'
            for url, title in notices.items()
        )
        pages = {url: '<div class="Content"><p>公告正文</p></div>' for url in notices}
        pages[search_url] = (
            f'<div class="res_list"><div class="List2"><ul>{rows}</ul></div>'
            '<div class="fenye"><a disabled="disabled">下一页</a></div></div>'
        )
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
