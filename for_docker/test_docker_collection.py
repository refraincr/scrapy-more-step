"""Entry-point tests against an isolated MySQL 8 database.

Set DOCKER_TEST_MYSQL=1 and provide MYSQL_HOST, MYSQL_PORT, MYSQL_USER and
MYSQL_PASSWORD for a test server where that user can create databases.
"""

import io
import json
import os
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from uuid import uuid4

import pymysql

import docker_collector
import mysql_store
from procurement_collector import heimao, intermediary, jiangxi_bidding, jiangxi_emall, xindian


DAY = "2026-12-07"
SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
XINDIAN_DETAIL = f"{xindian.ORIGIN}/noticeDetails_jyxx.html?infoid=x1&categorynum=002002001"
XINDIAN_PATH = "/jyxx/002002/002002001/20261207/x1.html"
XINDIAN_PUBLIC = xindian.ORIGIN + XINDIAN_PATH
INTERMEDIARY_DETAIL = f"{intermediary.ORIGIN}/jx-zjcs-pub/api/purchaseNotice/view/i1"
BIDDING_DETAIL = f"{jiangxi_bidding.RESULTS_URL.removesuffix('/page')}/getById/42"
EMALL_DETAIL = f"{jiangxi_emall.ORIGIN}/api/sparta/announcement/detail?requisitionId=e1&type=BIDDING_INVITATION"


def heimao_page(*notices):
    rows = "".join(
        f'<li><a href="/hwcg/{key}.jhtml">{title}</a>'
        f'<p><span class="Right10">所属栏目：<span><a>采购公告</a></span></span>'
        f'<span class="Gray Right">发布时间：{DAY}</span></p></li>' for key, title in notices
    )
    return (f'<div class="res_list"><div class="List2"><ul>{rows}</ul></div>'
            '<div class="fenye">共1条记录 1/1页</div></div>')


def heimao_detail(body):
    return f'<div class="Content">{body}</div>'


@unittest.skipUnless(os.environ.get("DOCKER_TEST_MYSQL") == "1", "requires an isolated MySQL server")
class DockerCollectionTest(unittest.TestCase):
    def initialize(self, *, old=False):
        database = "collector_test_" + uuid4().hex
        with pymysql.connect(
            host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
            port=int(os.environ.get("MYSQL_PORT", "3306")),
            user=os.environ["MYSQL_USER"], password=os.environ["MYSQL_PASSWORD"],
        ) as connection, connection.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE `{database}`")
        env = patch.dict(os.environ, {
            "MYSQL_DATABASE": database, "COLLECT_START_DATE": DAY, "COLLECT_END_DATE": DAY,
            "COLLECT_MAX_PAGES": "1", "COLLECT_KEYWORDS": "网络", "COLLECT_EXCLUDED_PHRASES": "",
            "COLLECT_MODEL_ENABLED": "false",
        })
        env.start()
        self.addCleanup(env.stop)
        schema = SCHEMA
        if old:
            schema = schema.replace("    procuring_party_names JSON NULL,\n", "").replace(
                "    detail_failure_reason TEXT NULL,\n", "",
            )
        with mysql_store.connect() as connection, connection.cursor() as cursor:
            for statement in schema.split(";"):
                if statement.strip():
                    cursor.execute(statement)
            if old:
                cursor.execute("""
                    INSERT INTO collection_runs (started_at,start_date,end_date,max_pages,requested_sources,
                       model_enabled,status,collected_count) VALUES (NOW(),%s,%s,1,JSON_ARRAY(),0,'complete',2)
                """, (DAY, DAY))
                cursor.execute("""
                    INSERT INTO notices (source,detail_url,detail_url_hash,title,published,category,
                        screening_status,first_run_id,last_run_id)
                    VALUES (%s,%s,UNHEX(SHA2(%s,256)),'旧标题',%s,'采购公告','仅初筛',1,1)
                """, (heimao.SOURCE, self.heimao_link("a"), self.heimao_link("a"), DAY))
                cursor.execute("""
                    INSERT INTO notices (source,detail_url,detail_url_hash,title,published,category,
                        screening_status,first_run_id,last_run_id)
                    VALUES (%s,%s,UNHEX(SHA2(%s,256)),'历史公告',%s,'采购公告','仅初筛',1,1)
                """, (heimao.SOURCE, self.heimao_link("history"), self.heimao_link("history"), DAY))
            connection.commit()

    @staticmethod
    def heimao_link(key):
        return f"https://{heimao.HOST}/hwcg/{key}.jhtml"

    def query(self, sql, args=None):
        with mysql_store.connect() as connection, connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()

    def batch(self, *, listings, details, model=False, all_sources=False, list_failure=False):
        def detail_response(source, request):
            body = details[request.full_url]
            if isinstance(body, Exception):
                raise body
            return body

        def xindian_list(request):
            if list_failure:
                raise URLError("fixture list unavailable")
            return json.dumps({"code": 200, "content": json.dumps({"result": {"records": [{
                "title": "网络复核", "webdate": DAY, "categorynum": "002002001",
                "infoid": "x1", "linkurl": XINDIAN_PATH,
            }], "totalcount": 1}})})

        def intermediary_list(request):
            return json.dumps({"code": "200", "data": {"purProjectList": {"content": [{
                "projectName": "网络中介", "publishDate": DAY, "projectCode": "i1",
            }], "number": 0, "totalPages": 1}}})

        def bidding_list(request):
            records = [{"bid": 42, "projectName": "网络招标", "noticeReleaseTime": DAY}]
            return json.dumps({"success": True, "code": "0", "data": {"records": records, "total": 1}})

        def emall_list(request):
            return json.dumps({"success": True, "result": {"list": [{
                "requisitionId": "e1", "title": "网络竞价", "type": "BIDDING_INVITATION",
                "pubTimestamp": int(datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp() * 1000),
            }], "total": 1}})

        def model_response(request, timeout):
            if "网络复核" in json.loads(request.data)["messages"][1]["content"]:
                raise URLError("fixture model unavailable")
            return json.dumps({"choices": [{"message": {"content": "通过"}}]}).encode()

        env = {
            "COLLECT_SOURCES": ",".join(docker_collector.SOURCE_IDS) if all_sources else "heimao",
            "COLLECT_MODEL_ENABLED": str(model).lower(), "COLLECT_MODEL_API_KEY": "fixture",
        }
        output = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(output))
            stack.enter_context(patch.dict(os.environ, env))
            stack.enter_context(patch.object(heimao, "fetch_html", return_value=listings))
            stack.enter_context(patch("procuring_party.fetch_text", side_effect=xindian_list))
            stack.enter_context(patch.object(intermediary, "source", partial(intermediary.source, send=intermediary_list)))
            stack.enter_context(patch.object(jiangxi_bidding, "source",
                                             partial(jiangxi_bidding.source, send=bidding_list)))
            stack.enter_context(patch.object(docker_collector, "emall_source",
                                             partial(jiangxi_emall.source, send=emall_list)))
            stack.enter_context(patch.object(docker_collector, "run_collection", partial(
                docker_collector.run_collection, send_model_request=model_response,
            )))
            detail_mock = stack.enter_context(patch("procuring_party.fetch_detail", side_effect=detail_response))
            code = docker_collector.main()
        urls = [call.args[1].full_url for call in detail_mock.call_args_list]
        return code, output.getvalue(), urls

    def test_all_sources_and_review_and_detail_failure(self):
        self.initialize()
        details = {
            self.heimao_link("a"): heimao_detail(
                "<p><span>采购人（甲）：甲公司（东区）</span><span>采购人 （乙）：乙公司</span></p>"
                "<p>代理机构：某公司</p>"
            ),
            self.heimao_link("failure"): URLError("fixture detail unavailable"),
            self.heimao_link("missing"): heimao_detail("<p>采购人信息</p><h2>二、中标信息</h2><p>名称：某供应商</p>"),
            self.heimao_link("filtered"): heimao_detail("<p>采购人：网络科技公司</p>"),
            XINDIAN_PUBLIC: '<div class="ewb-info-main"><p>采购人名称：某医院</p><p>供应商：某供应商</p></div>',
            INTERMEDIARY_DETAIL: json.dumps({"code": "200", "data": {
                "purchaseNoticeViewVo": {"purOrgName": "某市规划局", "projectName": "某项目"},
            }}),
            BIDDING_DETAIL: json.dumps({"success": True, "code": "0", "data": {
                "noticeContent": "<p>招标人：某市住建局</p>",
            }}),
            EMALL_DETAIL: json.dumps({"success": True, "result": {"content": "<p>采购单位名称：某小学</p>"}}),
        }
        page = heimao_page(("a", "网络改造"), ("failure", "网络失败"), ("missing", "网络缺值"), ("filtered", "普通采购"))
        code, report, urls = self.batch(listings=page, details=details, model=True, all_sources=True)
        self.assertEqual(code, 0)
        self.assertIn("详情读取失败 1 条", report)
        self.assertCountEqual(urls, set(details) - {self.heimao_link("filtered")})
        self.assertEqual(self.query("SELECT status,collected_count,review_count FROM collection_runs"),
                         (("complete", 6, 1),))
        for name in ("甲公司（东区）", "乙公司"):
            self.assertEqual(self.query(
                "SELECT title,detail_url FROM notices WHERE JSON_CONTAINS(procuring_party_names,JSON_QUOTE(%s))",
                (name,),
            ), (("网络改造", self.heimao_link("a")),))
        names = dict(self.query("SELECT title,procuring_party_names FROM notices"))
        self.assertEqual({title: json.loads(value) for title, value in names.items() if value}, {
            "网络改造": ["甲公司（东区）", "乙公司"], "网络复核": ["某医院"], "网络中介": ["某市规划局"],
            "网络招标": ["某市住建局"], "网络竞价": ["某小学"],
        })
        self.assertIsNone(names["网络失败"])
        self.assertIsNone(names["网络缺值"])
        self.assertEqual(self.query("SELECT detail_failure_reason FROM notices WHERE title='网络缺值'"), ((None,),))
        ((reason,),) = self.query("SELECT detail_failure_reason FROM notices WHERE title='网络失败'")
        self.assertIn("fixture detail unavailable", reason)
        ((status, reason),) = self.query("SELECT screening_status,review_reason FROM notices WHERE detail_url=%s", (XINDIAN_DETAIL,))
        self.assertEqual(status, "待复核")
        self.assertEqual(reason, "无法连接模型服务")

        code, report, urls = self.batch(listings=page, details=details, all_sources=True, list_failure=True)
        self.assertEqual(code, 2)
        self.assertIn("详情读取失败 1 条", report)
        self.assertNotIn(XINDIAN_PUBLIC, urls)
        ((status, failed),) = self.query("SELECT status,failed_sources FROM collection_runs WHERE id=2")
        self.assertEqual(status, "partial")
        self.assertIn(xindian.SOURCE, failed)

    def test_old_database_and_repeat_runs(self):
        self.initialize(old=True)
        page = heimao_page(("a", "网络改造"))
        attempts = [
            (heimao_detail("<p>招标人：甲公司、乙公司</p>"), ["甲公司", "乙公司"], False),
            (URLError("fixture timeout"), ["甲公司", "乙公司"], True),
            (heimao_detail("<p>采购项目名称：某项目</p>"), ["甲公司", "乙公司"], False),
            (
                heimao_detail("<p>采购人信息</p><p>成交信息</p><p>名称：某供应商</p>"),
                ["甲公司", "乙公司"],
                False,
            ),
            (heimao_detail("<p>采购人名称：丙公司</p>"), ["丙公司"], False),
        ]
        for run_id, (response, expected, failure) in enumerate(attempts, 2):
            code, report, _ = self.batch(listings=page, details={self.heimao_link("a"): response})
            self.assertEqual(code, 0)
            self.assertIn(f"详情读取失败 {int(failure)} 条", report)
            ((first, last, names, error),) = self.query(
                "SELECT first_run_id,last_run_id,procuring_party_names,detail_failure_reason "
                "FROM notices WHERE detail_url=%s", (self.heimao_link("a"),),
            )
            self.assertEqual((first, last), (1, run_id))
            self.assertEqual(json.loads(names), expected)
            self.assertEqual(bool(error), failure)
        self.assertEqual(self.query("SELECT title,procuring_party_names,last_run_id FROM notices WHERE id=2"),
                         (("历史公告", None, 1),))
        self.assertEqual(self.query("SELECT COUNT(*) FROM notices"), ((2,),))
        self.assertEqual(self.query("SELECT COUNT(*) FROM collection_runs"), ((1 + len(attempts),),))
