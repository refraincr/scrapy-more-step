import json
from contextlib import closing
from datetime import date
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.error import HTTPError, URLError
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector.collection import CollectionSettings, run_collection
from procurement_collector.model import ModelSettings
from test_collection import ORIGINAL, SEARCH, listing, search_page


class ModelRefinementTest(TestCase):
    def test_submits_only_unique_keyword_matches_and_exports_only_model_approvals(self) -> None:
        network = "网络改造采购公告"
        furniture = "办公家具及配套设备采购公告"
        pages = {SEARCH: search_page(
            listing(ORIGINAL, network, "2026-12-07", "采购公告")
            + listing(ORIGINAL, network, "2026-12-07", "采购公告")
            + listing("/hwcg/101.jhtml", "普通家具采购公告", "2026-12-07", "采购公告")
            + listing("/hwcg/102.jhtml", furniture, "2026-12-07", "采购公告")
        )}
        submitted = []

        def respond(request: Request, timeout: float) -> bytes:
            self.assertEqual(request.full_url, "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
            assert isinstance(request.data, bytes)
            body = json.loads(request.data)
            self.assertEqual(body["model"], "qwen4-max")
            system, user = body["messages"]
            self.assertEqual(system["role"], "system")
            for term in ("弱电", "无人机", "能源托管", "家具", "办公耗材", "常规维修"):
                self.assertIn(term, system["content"])
            self.assertEqual(user["role"], "user")
            announcement = json.loads(user["content"])
            submitted.append(announcement)
            decision = "通过" if announcement == {"title": network} else "拒绝"
            return json.dumps({"choices": [{"message": {"content": decision}}]}).encode()

        published = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(
                published, published, 1, Path(directory), keywords=("网络", "设备"),
                model=ModelSettings(api_key="test-key"),
            )
            result = run_collection(
                settings, report=lambda message: None, fetch=pages.__getitem__, send_model_request=respond,
            )
            self.assertTrue(result.complete)
            self.assertEqual(result.row_count, 1)
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(list(workbook["采集结果"].values)[1:], [
                    (network, published, "黑猫电子招采", "采购公告", ORIGINAL, "模型通过"),
                ])
        self.assertEqual(submitted, [{"title": network}, {"title": furniture}])

    def test_preserves_model_failures_for_review_and_continues_screening(self) -> None:
        titles = (
            "机房设备采购公告", "软件设备采购公告", "办公设备采购公告", "实验室设备采购公告",
            "工业设备采购公告", "监控设备采购公告",
        )
        links = [f"https://www.hmjtztb.com/hwcg/{number}.jhtml" for number in range(100, 106)]
        notices = [listing(link, title, "2026-12-07", "采购公告") for link, title in zip(links, titles)]
        pages = {SEARCH: search_page(notices[0] + "".join(notices))}
        responses = iter((
            URLError(TimeoutError()),
            HTTPError("https://model.invalid", 500, "Internal Server Error", Message(),
                      BytesIO(b'{"error":{"code":"RequestTimeOut"}}')),
            HTTPError("https://model.invalid", 403, "Forbidden", Message(),
                      BytesIO(b'{"error":{"code":"AllocationQuota.FreeTierOnly"}}')),
            b'{"choices":[{"message":{"content":null}}]}',
            b"[" * 2000 + b"]" * 2000,
            '{"choices":[{"message":{"content":"通过"}}]}'.encode(),
        ))

        def respond(request: Request, timeout: float) -> bytes:
            self.assertGreater(timeout, 0)
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return response

        published = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(
                published, published, 1, Path(directory), keywords=("设备",), model=ModelSettings(api_key="test-key"),
            )
            result = run_collection(
                settings, report=lambda message: None, fetch=pages.__getitem__, send_model_request=respond,
            )
            self.assertTrue(result.complete)
            self.assertEqual(result.row_count, 1)
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(workbook["采集结果"]["A2"].value, titles[-1])
                review = workbook["待复核"]
                self.assertEqual(review["G1"].value, "模型失败原因")
                self.assertEqual(list(review.values)[1:], [
                    (title, published, "黑猫电子招采", "采购公告", link, "待复核", reason)
                    for title, link, reason in zip(titles[:-1], links[:-1], (
                        "模型请求超时", "模型请求超时", "模型额度不足", "无法解析模型回复", "无法解析模型回复",
                    ), strict=True)
                ])
                self.assertEqual(review["E2"].hyperlink.target, links[0])

    def test_can_disable_the_model_for_a_keyword_only_run(self) -> None:
        pages = {SEARCH: search_page(listing(ORIGINAL, "监控设备采购公告", "2026-12-07", "采购公告"))}

        def unexpected_request(request: Request, timeout: float) -> bytes:
            self.fail("仅初筛模式发起了模型请求")

        published = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(published, published, 1, Path(directory), keywords=("监控",), model=None)
            result = run_collection(
                settings, report=lambda message: None, fetch=pages.__getitem__, send_model_request=unexpected_request,
            )
            self.assertEqual(result.row_count, 1)
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(workbook["采集结果"]["F2"].value, "仅初筛")

    def test_custom_model_without_a_complete_decision_goes_to_review(self) -> None:
        pages = {SEARCH: search_page(listing(ORIGINAL, "监控设备采购公告", "2026-12-07", "采购公告"))}

        def respond(request: Request, timeout: float) -> bytes:
            assert isinstance(request.data, bytes)
            body = json.loads(request.data)
            self.assertEqual(body["model"], "glm-5.3")
            self.assertNotIn("enable_thinking", body)
            return '{"choices":[{"finish_reason":"length","message":{"content":"通过"}}]}'.encode()

        published = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(
                published, published, 1, Path(directory), keywords=("监控",),
                model=ModelSettings(model_name="glm-5.3", api_key="test-key"),
            )
            result = run_collection(
                settings, report=lambda message: None, fetch=pages.__getitem__, send_model_request=respond,
            )
            self.assertEqual(result.row_count, 0)
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(workbook["待复核"]["G2"].value, "模型回复被截断")
