import json
from contextlib import closing
from datetime import date
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest import TestCase
from urllib.error import HTTPError, URLError
from urllib.request import Request

from openpyxl import load_workbook

from procurement_collector.collection import CollectionSettings, run_collection
from procurement_collector.model import INSTRUCTIONS, ModelSettings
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
            self.assertEqual(system, {"role": "system", "content": INSTRUCTIONS})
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
        self.assertCountEqual(submitted, [{"title": network}, {"title": furniture}])

    def test_sends_procurement_scope_rules_and_exports_only_approved_titles(self) -> None:
        unclear_crm = "黑猫CRM一期建设系统采购"
        physical_maintenance = "实体冲洗平台维护采购公告"
        data_maintenance = "政务数据平台年度运维采购公告"
        simulation = "智能模拟训练设备采购公告"
        display = "LED大屏采购公告"
        background = "通用设备采购公告（视频监控专项资金）"
        drone_equipment = "无人机采购及配套培训公告"
        drone_training = "无人机师资培训服务采购公告"
        decisions = {
            unclear_crm: "拒绝",
            physical_maintenance: "拒绝",
            data_maintenance: "通过",
            simulation: "通过",
            display: "通过",
            background: "拒绝",
            drone_equipment: "通过",
            drone_training: "拒绝",
        }
        pages = {SEARCH: search_page("".join(
            listing(f"/fwcggg/{number}.jhtml", title, "2026-12-07", "采购公告")
            for number, title in enumerate(decisions, start=100)
        ))}
        submitted = []

        def respond(request: Request, timeout: float) -> bytes:
            assert isinstance(request.data, bytes)
            system, user = json.loads(request.data)["messages"]
            policy = system["content"]
            self.assertIn("政务数据平台、信息系统、网络及其他信息化设施的运维服务", policy)
            self.assertIn("普通实体设施的维护、检测、维修，不得因名称包含平台、系统等词语而通过", policy)
            self.assertIn("虚拟仿真、智能模拟训练", policy)
            self.assertIn("LED显示屏及大屏", policy)
            self.assertIn("仅在采购单位名称、项目背景、地名或其他非采购对象中出现相关关键词，拒绝", policy)
            self.assertIn("无人机整机采购及直接配套的飞行培训", policy)
            announcement = json.loads(user["content"])
            submitted.append(announcement)
            return json.dumps({"choices": [{"message": {"content": decisions[announcement["title"]]}}]}).encode()

        published = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(
                published, published, 1, Path(directory),
                keywords=("系统", "平台", "设备", "大屏", "无人机"), model=ModelSettings(api_key="test-key"),
            )
            result = run_collection(
                settings, report=lambda message: None, fetch=pages.__getitem__, send_model_request=respond,
            )
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(
                    [cell.value for cell in workbook["采集结果"]["A"][1:]],
                    [data_maintenance, simulation, display, drone_equipment],
                )
                self.assertEqual(workbook["待复核"].max_row, 1)
        self.assertCountEqual(submitted, [{"title": title} for title in decisions])

    def test_starts_next_request_when_any_slot_frees_and_exports_in_collection_order(self) -> None:
        titles = tuple(f"监控设备采购公告 {number}" for number in range(5))
        pages = {SEARCH: search_page("".join(
            listing(f"/hwcg/{number}.jhtml", title, "2026-12-07", "采购公告")
            for number, title in enumerate(titles, start=100)
        ))}
        first_four_started = Barrier(4)
        fifth_started = Event()

        def respond(request: Request, timeout: float) -> bytes:
            assert isinstance(request.data, bytes)
            user = json.loads(request.data)["messages"][1]
            title = json.loads(user["content"])["title"]
            if title == titles[4]:
                fifth_started.set()
            else:
                first_four_started.wait(timeout=5)
                if title != titles[1]:
                    self.assertTrue(fifth_started.wait(timeout=5))
            if title == titles[2]:
                raise HTTPError("https://model.invalid", 429, "Too Many Requests", Message(), BytesIO())
            return '{"choices":[{"message":{"content":"通过"}}]}'.encode()

        published = date(2026, 12, 7)
        with TemporaryDirectory() as directory:
            settings = CollectionSettings(
                published, published, 1, Path(directory), keywords=("监控",),
                model=ModelSettings(api_key="test-key"),
            )
            result = run_collection(
                settings, report=lambda message: None, fetch=pages.__getitem__, send_model_request=respond,
            )
            self.assertEqual(result.row_count, 4)
            with closing(load_workbook(result.workbook)) as workbook:
                self.assertEqual(
                    [cell.value for cell in workbook["采集结果"]["A"][1:]],
                    [titles[0], titles[1], titles[3], titles[4]],
                )
                self.assertEqual(workbook["待复核"].max_row, 2)
                self.assertEqual(workbook["待复核"]["A2"].value, titles[2])
                self.assertEqual(workbook["待复核"]["G2"].value, "模型服务限流（HTTP 429）")

    def test_preserves_model_failures_for_review_and_continues_screening(self) -> None:
        titles = (
            "机房设备采购公告", "软件设备采购公告", "办公设备采购公告", "实验室设备采购公告",
            "工业设备采购公告", "监控设备采购公告",
        )
        links = [f"https://www.hmjtztb.com/hwcg/{number}.jhtml" for number in range(100, 106)]
        notices = [listing(link, title, "2026-12-07", "采购公告") for link, title in zip(links, titles)]
        pages = {SEARCH: search_page(notices[0] + "".join(notices))}
        fixtures: tuple[bytes | Exception, ...] = (
            URLError(TimeoutError()),
            HTTPError("https://model.invalid", 500, "Internal Server Error", Message(),
                      BytesIO(b'{"error":{"code":"RequestTimeOut"}}')),
            HTTPError("https://model.invalid", 403, "Forbidden", Message(),
                      BytesIO(b'{"error":{"code":"AllocationQuota.FreeTierOnly"}}')),
            b'{"choices":[{"message":{"content":null}}]}',
            b"[" * 2000 + b"]" * 2000,
            '{"choices":[{"message":{"content":"通过"}}]}'.encode(),
        )
        responses = dict(zip(titles, fixtures, strict=True))

        def respond(request: Request, timeout: float) -> bytes:
            self.assertGreater(timeout, 0)
            assert isinstance(request.data, bytes)
            user = json.loads(request.data)["messages"][1]
            response = responses[json.loads(user["content"])["title"]]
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
