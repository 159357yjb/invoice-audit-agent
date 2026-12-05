"""票据文本抽取层：把「一段文字」变成「一张结构化票据」。

【在链路里的位置】
    AuditAgent.audit() 的第一步。输入 payload（主要是 raw_text 字符串），
    输出 Invoice 对象（date、金额、购销方、税号等字段）。
    本层只做抽取，**不做任何合规判断**；判定全部交给 rules.py。

【两种抽取器，可替换】
    RegexExtractor  —— 本地正则，零依赖、离线可跑、测试用；结果标 regex。
    LLMExtractor    —— 调 OpenAI 兼容的 /chat/completions，让模型输出 JSON；
                       结果标 llm。没有 SDK，只用标准库 urllib 发 HTTP。
    build_extractor(use_llm) 决定用哪个；想接自己的 OCR / 视觉模型，
    只要实现 BaseExtractor.extract() 返回 Invoice 即可，其它模块不用改。

【为什么用提示词而不是 function calling】
    请求体里只有 model / temperature / messages，靠 system 提示约束
    「只输出 JSON、字段白名单、不许编造」，再用 Invoice.from_dict()
    做字段白名单过滤和数值转换。temperature=0 尽量让结果可复现。
    这不是原生工具调用，模型也不决定下一步做什么。

【三级降级中的第一级】
    缺密钥 → 直接抛 ExtractorUnavailable 让调用方回退正则；
    调用超时 / 返回非 JSON / 结构不对 → 同样抛异常并带上原因。
    回退后 invoice.extractor 会被改成 regex-fallback，报告里能看到。

【环境变量（由 cli.load_dotenv 从本地 .env 读入，密钥不进仓库）】
    INVOICE_LLM_BASE_URL   对话接口根地址（末尾自动去掉斜杠）
    INVOICE_LLM_API_KEY    密钥；为空表示没配，直接走本地抽取
    INVOICE_LLM_MODEL      模型名
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from abc import ABC, abstractmethod
from typing import Any, Dict

from .models import Invoice


class ExtractorUnavailable(Exception):
    """抽取器缺少配置或调用失败，调用方应回退到本地抽取。"""


# 每个键对应 Invoice 的一个字段。样本票据是「标签: 值」的纯文本，
# 所以正则统一用 \s*[:：]\s* 兼容中英文冒号与空格，金额允许 ¥ / ￥ 前缀。
# 匹配不到的字段留空，之后由 check_required_fields 判「必填字段缺失」，
# 而不是在这里猜一个默认值 —— 抽取层不替规则层做决定。
_TEXT_PATTERNS = {
    "code": r"发票代码\s*[:：]\s*([A-Za-z0-9]{8,20})",
    "number": r"发票号码\s*[:：]\s*([0-9]{8,20})",
    "issue_date": r"开票日期\s*[:：]\s*([0-9]{4}\s*[-/年]\s*[0-9]{1,2}\s*[-/月]\s*[0-9]{1,2}\s*日?)",
    "buyer": r"购买方名称\s*[:：]\s*([^\s\n]+)",
    "buyer_tax_id": r"购买方税号\s*[:：]\s*([A-Za-z0-9]{15,20})",
    "seller": r"销售方名称\s*[:：]\s*([^\s\n]+)",
    "seller_tax_id": r"销售方税号\s*[:：]\s*([A-Za-z0-9]{15,20})",
    "category": r"费用类别\s*[:：]\s*([A-Za-z0-9_\u4e00-\u9fff]+)",
    "amount": r"金额\s*[:：]\s*[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)",
    "tax": r"税额\s*[:：]\s*[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)",
    "total": r"价税合计\s*[:：]\s*[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)",
}

_DATE_RE = re.compile(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})")


def normalize_date(value: str) -> str:
    """把 2026年11月20日 / 2026/11/20 统一成 2026-11-20。"""
    match = _DATE_RE.search(value or "")
    if not match:
        return (value or "").strip()
    year, month, day = match.groups()
    return "%04d-%02d-%02d" % (int(year), int(month), int(day))


def parse_text(text: str) -> Dict[str, Any]:
    """从票据文本中按标签抽取字段。"""
    found: Dict[str, Any] = {}
    for key, pattern in _TEXT_PATTERNS.items():
        match = re.search(pattern, text or "")
        if not match:
            continue
        value = match.group(1).strip()
        found[key] = normalize_date(value) if key == "issue_date" else value
    return found


class BaseExtractor(ABC):
    """抽取器的统一契约：一个 extract() 方法，输入字典、输出 Invoice。

    想接百度 OCR、视觉大模型或业务系统里已经结构化好的单据，
    只需实现这个接口（或继承 RegexExtractor 覆写部分逻辑），
    Agent / 工作流 / Web 服务都不用改。
    """

    name = "base"

    @abstractmethod
    def extract(self, payload: Dict[str, Any]) -> Invoice:
        """payload 至少含 raw_text；也可直接给出已结构化的字段。

        实现类必须自行设置 invoice.extractor 标记来源，
        报告里的「抽取方式」就靠它区分 llm / regex / regex-fallback。
        """


class RegexExtractor(BaseExtractor):
    """零依赖的本地抽取器，用于演示、离线运行和回归测试。"""

    name = "regex"

    def extract(self, payload: Dict[str, Any]) -> Invoice:
        text = str(payload.get("raw_text", "") or "")
        parsed = parse_text(text)

        # 显式提供的结构化字段优先级最高（覆盖正则结果），
        # 这样测试样本可以直接写 amount / total 而不必拼票据文本；
        # raw_text / source / extractor 三个键不参与覆盖。
        overrides = {
            key: value
            for key, value in payload.items()
            if key not in ("raw_text", "source", "extractor")
            and value not in (None, "")
        }
        merged = {**parsed, **overrides}
        merged["issue_date"] = normalize_date(str(merged.get("issue_date", "")))

        invoice = Invoice.from_dict(merged)
        invoice.raw_text = text
        invoice.source = str(payload.get("source", "") or "")
        invoice.extractor = self.name
        return invoice


# 提示词三要素：角色与输出格式约束、字段白名单、禁止编造。
# 没有用 function calling / JSON Schema，靠这段文本 + 解析后白名单过滤
# 保证输出能被 Invoice.from_dict() 安全接住。
_LLM_PROMPT = """你是票据信息抽取器。从下面的票据文本中抽取字段，只返回 JSON 对象，不要解释。
允许字段：code(发票代码), number(发票号码), issue_date(YYYY-MM-DD), seller, seller_tax_id,
buyer, buyer_tax_id, category, amount(不含税金额,数字), tax(税额,数字), total(价税合计,数字)。
文本中没有的字段留空字符串或 0，不要编造。

票据文本：
"""


class LLMExtractor(BaseExtractor):
    """OpenAI 兼容接口的结构化抽取，使用标准库 HTTP 调用，无需安装 SDK。

    请求发到 base_url + /chat/completions，用 Bearer 密钥鉴权。
    这里刻意不传 tools / tool_choice / response_format：本项目没有
    原生工具调用，靠提示词约束「只输出 JSON」，再用 Invoice.from_dict()
    做字段白名单过滤。想换模型服务商，只要它兼容这套接口即可。
    """

    name = "llm"

    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        timeout: int = 20,
    ) -> None:
        # 优先用构造参数，其次读环境变量；base_url 末尾去斜杠避免拼出 //chat
        self.base_url = (base_url or os.getenv("INVOICE_LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key or os.getenv("INVOICE_LLM_API_KEY", "")
        self.model = model or os.getenv("INVOICE_LLM_MODEL", "gpt-4o-mini")
        self.timeout = timeout

    def extract(self, payload: Dict[str, Any]) -> Invoice:
        """把票据文本交给模型，解析成 Invoice；任何异常都转成可降级的异常。

        没配密钥直接抛 ExtractorUnavailable（调用方回退正则）；
        调用失败、返回不是 JSON 对象、结构异常也统一抛同一异常并带原因，
        这样 Agent 只需捕获一种异常就能完成「留痕式降级」。
        """
        if not self.api_key:
            raise ExtractorUnavailable("未配置 INVOICE_LLM_API_KEY")

        text = str(payload.get("raw_text", "") or "")
        # temperature=0 尽量让抽取结果可复现；system 提示强调「只输出 JSON」。
        # _LLM_PROMPT 里列了字段白名单并明确禁止编造，缺失字段留空/0。
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": "你只输出 JSON，不输出任何其他内容。"},
                {"role": "user", "content": _LLM_PROMPT + text},
            ],
        }
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = json.loads(response.read().decode("utf-8"))
            content = raw["choices"][0]["message"]["content"]
            data = json.loads(content)
            if not isinstance(data, dict):
                raise ValueError("模型返回的不是 JSON 对象")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ExtractorUnavailable("模型抽取失败: %s" % exc) from exc

        # 模型返回的 JSON 也不能直接信：from_dict() 只认白名单字段，
        # 金额做 float 转换，其余字段转字符串并去空格。
        invoice = Invoice.from_dict(data)
        invoice.raw_text = text
        invoice.source = str(payload.get("source", "") or "")
        invoice.issue_date = normalize_date(invoice.issue_date)
        invoice.extractor = self.name
        return invoice


def build_extractor(use_llm: bool = False) -> BaseExtractor:
    """工厂方法：一处决定用 LLM 还是正则，调用方无需知道具体实现。

    use_llm 来自 CLI 的 --llm、.env 的 INVOICE_DEFAULT_AI_MODE，
    或页面上的 AI 模式开关。返回的对象都实现 BaseExtractor，
    所以换成自己的 OCR 适配器时只改这里一行。
    """
    return LLMExtractor() if use_llm else RegexExtractor()
