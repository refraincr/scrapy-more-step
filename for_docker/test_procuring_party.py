import unittest

from procuring_party import extract_names, split_names
from procurement_collector import heimao, intermediary, jiangxi_bidding, jiangxi_emall, xindian


class ProcuringPartyTest(unittest.TestCase):
    def test_explicit_roles_follow_body_order(self):
        cases = (
            (heimao.SOURCE, "<p>采购代理机构：某代理公司受江西甲公司委托，对该项目进行招标采购。</p>",
             ("江西甲公司",)),
            (xindian.SOURCE, "<p>1.采购人信息</p><p>名 称：某医院（东区）</p>", ("某医院（东区）",)),
            (intermediary.SOURCE, "<dl><dt>项目业主</dt><dd>某市规划局</dd></dl>", ("某市规划局",)),
            (jiangxi_bidding.SOURCE, "<table><tr><td>招标人</td><td>甲公司、乙公司（甲、乙园区）</td></tr></table>",
             ("甲公司", "乙公司（甲、乙园区）")),
            (jiangxi_emall.SOURCE, "<p>采购单位名称：某小学</p>", ("某小学",)),
        )
        for source, fields, expected in cases:
            with self.subTest(source=source):
                html = ("<h1>采购人：标题里的单位</h1><p>项目名称：采购项目</p>"
                        + fields + "<p>代理机构：某代理公司</p><p>供应商名称：某供应商</p>")
                self.assertEqual(extract_names(source, html), expected)

    def test_names_preserve_internal_punctuation(self):
        self.assertEqual(split_names("甲公司（东区、南区）；乙公司（分部，第二园区）"),
                         ("甲公司（东区、南区）", "乙公司（分部，第二园区）"))

    def test_purchaser_names_preserve_commas(self):
        html = "<p>采购人：National Instruments, Inc.、甲公司，中国分部</p>"
        self.assertEqual(extract_names(heimao.SOURCE, html),
                         ("National Instruments, Inc.", "甲公司，中国分部"))

    def test_inline_numbered_purchaser_fields_are_separate_names(self):
        for fields in (
            "采购人（甲）：National Instruments, Inc.，采购人（乙）：乙公司",
            "采购人（甲）：National Instruments, Inc.、采购人 （乙）：乙公司",
            "采购人（甲）：National Instruments, Inc.｜采购人（乙）：乙公司",
            "<span>采购人（甲）：National Instruments, Inc.</span><span>采购人（乙）：乙公司</span>",
        ):
            with self.subTest(fields=fields):
                self.assertEqual(extract_names(heimao.SOURCE, f"<p>{fields}</p>"),
                                 ("National Instruments, Inc.", "乙公司"))

    def test_role_label_inside_name_parentheses_does_not_start_a_field(self):
        html = "<p>采购人：甲公司（曾用名，采购人（甲）：旧公司）采购人（乙）：乙公司</p>"
        self.assertEqual(extract_names(heimao.SOURCE, html), ("甲公司（曾用名，采购人（甲）：旧公司）", "乙公司"))

    def test_comma_separates_purchasers_with_explicit_joint_roles(self):
        html = "<p>采购人：甲公司（牵头单位），National Instruments, Inc.（成员单位）</p>"
        self.assertEqual(extract_names(heimao.SOURCE, html),
                         ("甲公司（牵头单位）", "National Instruments, Inc.（成员单位）"))

    def test_inline_fields_do_not_add_other_roles(self):
        html = ("<p>招标人：甲公司（东区，原名：甲厂），代理机构：乙公司；"
                "招标人：丙公司 供应商名称：丁公司；项目名称：戊项目</p>")
        self.assertEqual(extract_names(heimao.SOURCE, html), ("甲公司（东区，原名：甲厂）", "丙公司"))

    def test_inline_contact_information_ends_purchaser_name(self):
        html = "<p>采购人：甲公司 联系方式：010-12345678</p>"
        self.assertEqual(extract_names(heimao.SOURCE, html), ("甲公司",))

    def test_missing_explicit_name(self):
        for heading in ("采购代理机构信息", "采购代理机构联系方式", "供应商相关信息"):
            with self.subTest(heading=heading):
                html = f"<p>采购人信息</p><p>地 址：某路</p><p>{heading}</p><p>名称：某公司</p>"
                self.assertEqual(extract_names(xindian.SOURCE, html), ())

    def test_missing_name_placeholder_with_sentence_punctuation(self):
        for placeholder in ("无。", "详见公告。"):
            with self.subTest(placeholder=placeholder):
                html = f"<p>采购人：{placeholder}</p>"
                self.assertEqual(extract_names(heimao.SOURCE, html), ())

    def test_supplier_section_does_not_supply_a_missing_purchaser_name(self):
        for purchaser in ("<p>采购人信息</p>", "<p>采购人名称：</p>"):
            for supplier in ("中标供应商信息", "成交供应商信息：", "中标单位信息", "中标（成交）供应商信息"):
                with self.subTest(purchaser=purchaser, supplier=supplier):
                    html = f"{purchaser}<p>2. {supplier}</p><p>名称：某供应商</p>"
                    self.assertEqual(extract_names(xindian.SOURCE, html), ())

    def test_supplier_heading_ends_purchaser_section(self):
        for heading in ("<h2>二、中标供应商信息</h2>", "<h2>二、中标信息</h2>", "<p>二、成交信息：</p>"):
            with self.subTest(heading=heading):
                html = f"<p>采购人信息</p>{heading}<p>名称：某供应商</p><p>采购人名称：某医院</p>"
                self.assertEqual(extract_names(xindian.SOURCE, html), ("某医院",))

    def test_award_heading_is_not_the_value_of_an_empty_purchaser_field(self):
        html = "<p>采购人名称：</p><p>中标信息</p><p>名称：某供应商</p>"
        self.assertEqual(extract_names(xindian.SOURCE, html), ())
