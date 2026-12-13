"""Read the public notice bodies used by the Docker collector."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from http.client import HTTPException
from ssl import OP_LEGACY_SERVER_CONNECT, OP_NO_RENEGOTIATION, create_default_context
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, OpenerDirector, Request, build_opener

from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, PageElement, Tag

from procurement_collector import heimao, intermediary, jiangxi_bidding, jiangxi_emall, xindian
from procurement_collector.sources import SiteError, fetch_text


@dataclass(frozen=True)
class Detail:
    names: tuple[str, ...] = ()
    failure: str | None = None


ROLE = r"(?:联合采购人|联合招标人|采购人|采购单位|招标人|招标单位|采购方|竞价采购单位)"
PROJECT_OWNER = r"(?:委托单位|项目业主)"
ROLE_QUALIFIER = r"(?:\s*[（(]\s*[甲乙丙丁0-9]+\s*[）)])?"
JOINT_PURCHASER_ROLE = re.compile(r"[（(](?:联合体)?(?:牵头(?:人|单位)|成员(?:单位)?)[）)]\s*$")
OTHER_PARTIES = (
    r"(?:采购|招标)?代理(?:机构|单位)|(?:中标(?:[（(]成交[）)])?|成交)?供应商|(?:中标|成交)单位"
)
AWARD_SECTION = r"(?:中标(?:[（(]成交[）)])?|成交)(?:信息|结果)"
OTHER_SECTION = re.compile(rf"^(?:{OTHER_PARTIES}|项目联系|{AWARD_SECTION}\s*(?:[:：]|$))")
OTHER_FIELDS = (
    rf"{OTHER_PARTIES}|{AWARD_SECTION}|"
    r"公告发布(?:平台|单位)|采购项目|招标项目|项目|联系人|联系电话|联系\s*方式|联系地址|地址"
)
FIELD_START = re.compile(
    rf"\s*(?:(?P<purchaser>(?:{ROLE}|{PROJECT_OWNER}){ROLE_QUALIFIER}(?:全称|名称|信息)?)"
    rf"|(?:{OTHER_FIELDS})(?:全称|名称|信息)?)\s*[:：]"
)
FIELD_SEPARATORS = "、，,；;。|｜ \t\u3000"
NUMBERING = r"^(?:[（(]?[一二三四五六七八九十\d]+[）)、．.]\s*)+"
BLOCKS = {"br", "dd", "div", "dt", "li", "p", "section", "td", "th", "tr"}
IGNORE = "head, script, style, noscript, template, iframe, nav, header, footer, form, [hidden]"
MISSING = {"无", "暂无", "不详", "详见公告", "详见附件", "详见正文", "未填写", "不适用", "-", "--", "/", "—"}
COMMISSIONED_PURCHASE = re.compile(
    r"受\s*([^。；;：:\n]{2,100}?)\s*(?:的)?委托[，,]?\s*(?:就|对|为|组织|开展|进行|代理)"
    r"[^。；;\n]{0,150}(?:招标|采购|竞价).{0,12}"
)


def unparenthesized_positions(value: str) -> Iterator[int]:
    depth = 0
    for index, char in enumerate(value):
        if char in "(（":
            depth += 1
        elif char in ")）" and depth:
            depth -= 1
        elif depth == 0:
            yield index


def split_fields(line: str) -> Iterator[str]:
    start = 0
    field = FIELD_START.match(line)
    for index in unparenthesized_positions(line):
        if field and index < field.end():
            continue
        separated = line[index] in FIELD_SEPARATORS
        if not separated and (not field or not field["purchaser"]):
            continue
        next_start = index + 1 if separated else index
        next_field = FIELD_START.match(line, next_start)
        if next_field and (separated or next_field["purchaser"]):
            yield line[start:index].strip()
            start, field = next_start, next_field
    yield line[start:].strip()


def split_names(value: str) -> tuple[str, ...]:
    """Split explicit lists and retain punctuation belonging to each name."""
    names = []
    start = 0
    for index in unparenthesized_positions(value):
        if value[index] not in "、，,；;":
            continue
        if value[index] in "，," and not JOINT_PURCHASER_ROLE.search(value, start, index):
            continue
        names.append(value[start:index])
        start = index + 1
    names.append(value[start:])
    return tuple(dict.fromkeys(
        name for part in names
        if (name := part.strip().rstrip("。").rstrip()) and name not in MISSING
    ))


def body_lines(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select(IGNORE):
        node.decompose()

    def collect(node: PageElement) -> str:
        if isinstance(node, NavigableString):
            return "" if isinstance(node, Comment) else re.sub(r"[\r\n\t]+", " ", str(node))
        if not isinstance(node, Tag):
            return ""
        text = "".join(collect(child) for child in node.children)
        if node.name in ("h1", "h2"):
            # Exclude page titles while retaining headings that end a purchaser section.
            heading = re.sub(NUMBERING, "", text.strip())
            return f"\n{text}\n" if OTHER_SECTION.match(heading) else ""
        return f"\n{text}\n" if node.name in BLOCKS else text

    return [re.sub(NUMBERING, "", line.strip()) for line in collect(soup).splitlines() if line.strip()]


def extract_names(source: str, html: str, *, require_body: bool = False) -> tuple[str, ...]:
    lines = body_lines(html)
    if require_body and not lines:
        raise SiteError("公告详情正文为空")
    roles = f"(?:{ROLE}|{PROJECT_OWNER})" if source == intermediary.SOURCE else ROLE
    role = re.compile(rf"^{roles}{ROLE_QUALIFIER}(?:全称|名称|信息)?\s*(?:[:：]\s*(.*))?$")
    section = re.compile(rf"^{roles}信息\s*[:：]?$")
    name_field = re.compile(r"^名\s*称\s*[:：]\s*(.*)$")
    other_field = re.compile(r"^.{1,16}[:：]")
    names: list[str] = []
    pending = False
    in_role_section = False
    for line in (field for paragraph in lines for field in split_fields(paragraph) if field):
        match = role.fullmatch(line)
        outside_role = OTHER_SECTION.match(line)
        if section.fullmatch(line):
            in_role_section, pending = True, False
        elif match:
            value = match[1]
            names.extend(split_names(value or ""))
            pending, in_role_section = not value, False
        elif in_role_section and (field := name_field.fullmatch(line)):
            names.extend(split_names(field[1]))
            pending, in_role_section = not field[1], False
        elif pending and not outside_role and not other_field.match(line):
            names.extend(split_names(line))
            pending = False
        else:
            pending = False
            if outside_role:
                in_role_section = False
            if source in (heimao.SOURCE, xindian.SOURCE, jiangxi_bidding.SOURCE):
                names.extend(name for match in COMMISSIONED_PURCHASE.finditer(line) for name in split_names(match[1]))
    return tuple(dict.fromkeys(names))


def read_xindian_search(request: Request, detail_links: dict[str, str]) -> str:
    response = fetch_text(request)
    try:
        records = json.loads(json.loads(response)["content"])["result"]["records"]
    except (ValueError, KeyError, TypeError):
        return response  # The shared list reader reports invalid list responses.
    if not isinstance(records, list):
        return response
    for record in records:
        if not isinstance(record, dict):
            continue
        path, identifier, category = (record.get(key) for key in ("linkurl", "infoid", "categorynum"))
        if not (isinstance(path, str) and isinstance(identifier, str) and isinstance(category, str)):
            continue
        try:
            public_link = urljoin(xindian.SEARCH_URL, path.strip())
            parts = urlsplit(public_link)
        except ValueError:
            continue
        if parts.netloc != urlsplit(xindian.ORIGIN).netloc or not parts.path.startswith("/jyxx/"):
            continue
        if parts.scheme != "https" or not parts.path.endswith(".html"):
            continue
        query = urlencode({"infoid": identifier.strip(), "categorynum": category.strip()})
        # Use the public detail path supplied by the same search result. The shared
        # collector's browser-oriented link remains the notice's stored identity.
        detail_links[f"{xindian.ORIGIN}/noticeDetails_jyxx.html?{query}"] = public_link
    return response


def request_for(source: str, link: str) -> Request:
    parts = urlsplit(link)
    if parts.scheme not in ("http", "https") or parts.username or parts.password:
        raise SiteError("详情链接无效")
    headers = {"User-Agent": "ProcurementNoticeCollector/0.1"}
    identifier = parts.path.rsplit("/", 1)[-1]
    if source == intermediary.SOURCE:
        url = f"{intermediary.ORIGIN}/jx-zjcs-pub/api/purchaseNotice/view/{identifier}"
    elif source == jiangxi_bidding.SOURCE:
        url = f"{jiangxi_bidding.RESULTS_URL.removesuffix('/page')}/getById/{identifier}"
    elif source == jiangxi_emall.SOURCE:
        url = f"{jiangxi_emall.ORIGIN}/api/sparta/announcement/detail?{parts.query}"
    else:
        return Request(link, headers=headers)
    return Request(url, headers={**headers, "Referer": link, "Accept": "application/json"})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str,
    ) -> None:
        return None


@cache
def emall_opener() -> OpenerDirector:
    context = create_default_context()
    context.options |= OP_LEGACY_SERVER_CONNECT | OP_NO_RENEGOTIATION
    return build_opener(HTTPSHandler(context=context), NoRedirect())


def fetch_detail(source: str, request: Request) -> str:
    if source == jiangxi_emall.SOURCE:
        with emall_opener().open(request, timeout=15) as response:
            body: bytes = response.read()
            return body.decode(response.headers.get_content_charset() or "utf-8")

    def validate_url(url: str) -> None:
        final = urlsplit(url)
        requested = urlsplit(request.full_url)
        if final.path.rstrip("/") in ("", "/index.html", "/jx-zjcs-qt/home") or final.hostname != requested.hostname:
            raise SiteError("详情请求跳转到首页或其他站点")

    return fetch_text(request, validate_url=validate_url)


def detail_names(source: str, response: str) -> tuple[str, ...]:
    if source == intermediary.SOURCE:
        payload = json.loads(response)
        if str(payload["code"]) != "200":
            raise SiteError(f"采购公告详情查询失败（状态 {payload['code']}）")
        fields = payload["data"]["purchaseNoticeViewVo"]
        if not isinstance(fields, dict) or not fields:
            raise SiteError("采购公告详情数据为空")
        value = fields.get("purOrgName")
        return split_names(value) if isinstance(value, str) else ()
    if source == jiangxi_bidding.SOURCE:
        payload = json.loads(response)
        if payload["success"] is not True or str(payload["code"]) != "0":
            raise SiteError(f"招标公告详情查询失败（状态 {payload.get('code')}）")
        response = payload["data"]["noticeContent"]
    if source == jiangxi_emall.SOURCE:
        payload = json.loads(response)
        if payload["success"] is not True:
            raise SiteError(f"竞价公告详情查询失败（状态 {payload.get('code')}）")
        response = payload["result"]["content"]
    if not isinstance(response, str):
        raise SiteError("公告详情正文为空")
    if source == heimao.SOURCE:
        body = BeautifulSoup(response, "html.parser").select_one(".Content")
        if body is None:
            raise SiteError("未找到黑猫公告详情正文")
        response = str(body)
    if source == xindian.SOURCE:
        if 'id="captcha-iframe"' in response or "tianai-captcha" in response:
            raise SiteError("新点公告详情要求站点验证")
        body = BeautifulSoup(response, "html.parser").select_one(
            ".ewb-info-main, article, .ewb-article-content, .ewb-detail-content, #newsContent"
        )
        if body is None:
            raise SiteError("未找到新点公告详情正文")
        response = str(body)
    return extract_names(source, response, require_body=True)


def read_detail(source: str, link: str) -> Detail:
    try:
        request = request_for(source, link)
        return Detail(detail_names(source, fetch_detail(source, request)))
    except (SiteError, OSError, HTTPException, ValueError, LookupError, TypeError) as error:
        return Detail(failure=f"{type(error).__name__} · {error}"[:2000])
