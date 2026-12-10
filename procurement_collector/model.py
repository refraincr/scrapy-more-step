"""Refine a public announcement title using a compatible chat completions API."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from http.client import HTTPException
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_MODEL = "qwen4-max"
MODEL_TIMEOUT = 20.0
SendModelRequest = Callable[[Request, float], bytes]
QUOTA_CODES = {"AllocationQuota.FreeTierOnly", "Arrearage", "Throttling.AllocationQuota", "insufficient_quota"}

INSTRUCTIONS = (
    "你负责根据采购公告标题识别实际采购对象，筛选信息化采购机会。"
    "仅当标题能够明确识别出信息化交付物或关注设备时才通过，不得仅凭关键词判断。"
    "信息化采购包括软件开发与采购、信息系统、数据平台、网络设备、计算机设备、视频监控设备及LED显示屏或大屏。"
    "CRM、ERP、OA等缩写，以及系统、平台、建设、智慧、智能、数字化等泛化词，单独出现或作为项目名称的一部分时，不足以证明属于信息化采购，必须有明确的信息化采购对象或功能依据。"
    "专有名称、品牌名称、项目代号及业务名称不得自行推断其技术属性。例如「黑猫CRM一期建设系统采购」未明确实际信息化交付内容，应拒绝。"
    "具备智能模拟训练或虚拟仿真功能的系统、平台和设备应收录。"
    "政务数据平台运维应收录，实体冲洗平台维护应跳过。"
    "无人机采购及配套培训应收录，仅采购无人机师资培训服务应跳过。"
    "网络设备、视频监控设备及LED显示屏或大屏属于关注设备。"
    "仅采购单位名称、地名或项目背景提及关注词，或者标题不足以识别实际采购对象时，应拒绝。"
    "只回复「通过」或「拒绝」，不得附加任何解释。"
)


@dataclass(frozen=True)
class ModelSettings:
    base_url: str = DEFAULT_BASE_URL
    model_name: str = DEFAULT_MODEL
    api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        endpoint = urlsplit(self.base_url)
        if (endpoint.scheme not in ("https", "http") or not endpoint.hostname
                or endpoint.username is not None or endpoint.query or endpoint.fragment):
            raise ValueError("请输入有效的模型服务地址。")
        if endpoint.scheme == "http" and endpoint.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("远程模型服务地址必须使用 HTTPS。")
        if not self.model_name.strip():
            raise ValueError("请输入模型名称。")
        if self.api_key and (not self.api_key.isascii() or not self.api_key.isprintable()):
            raise ValueError("请输入有效的 API 密钥。")


class ModelError(Exception):
    """A model request did not yield a screening decision."""


class _NoRedirect(HTTPRedirectHandler):
    # The API key is scoped to the configured service.
    def redirect_request(self, req: Request, fp: object, code: int, msg: str,
                         headers: object, newurl: str) -> None:
        return None


def send_request(request: Request, timeout: float) -> bytes:
    with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
        return cast(bytes, response.read())


def refine_title(title: str, settings: ModelSettings, send: SendModelRequest) -> bool:
    if not settings.api_key:
        raise ModelError("未配置模型密钥")
    body: dict[str, object] = {
        "model": settings.model_name,
        "messages": [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps({"title": title}, ensure_ascii=False)},
        ],
    }
    if settings.model_name == DEFAULT_MODEL and urlsplit(settings.base_url).hostname == "dashscope.aliyuncs.com":
        body["enable_thinking"] = False
    request = Request(
        f"{settings.base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings.api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        data = send(request, MODEL_TIMEOUT)
    except HTTPError as error:
        raise ModelError(_http_failure(error)) from None
    except (TimeoutError, URLError) as error:
        if isinstance(error, TimeoutError) or isinstance(error.reason, TimeoutError):
            raise ModelError("模型请求超时") from None
        raise ModelError("无法连接模型服务") from None
    except (HTTPException, OSError, ValueError):
        raise ModelError("模型请求失败") from None

    try:
        response = json.loads(data)
        choice = response["choices"][0]
        content = choice["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        raise ModelError("无法解析模型回复") from None
    finish_reason = choice.get("finish_reason", "stop")
    if finish_reason == "length":
        raise ModelError("模型回复被截断")
    if finish_reason != "stop":
        raise ModelError("模型回复未正常完成")
    decision = content.strip() if isinstance(content, str) else ""
    if decision == "通过":
        return True
    if decision == "拒绝":
        return False
    raise ModelError("无法解析模型回复")


def _http_failure(error: HTTPError) -> str:
    code: object = None
    with error:
        try:
            body = json.loads(error.read(8192))
            details = body.get("error", body) if isinstance(body, dict) else None
            if isinstance(details, dict):
                code = details.get("code")
        except (HTTPException, OSError, ValueError, RecursionError):
            pass
    if error.code == 402 or (isinstance(code, str) and code in QUOTA_CODES):
        return "模型额度不足"
    if error.code in (408, 504) or code in ("RequestTimeOut", "timeout.data_inspection"):
        return "模型请求超时"
    if error.code == 429:
        return "模型服务限流（HTTP 429）"
    return f"模型服务请求失败（HTTP {error.code}）"
