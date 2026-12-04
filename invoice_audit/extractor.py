"""票据文本抽取层。

这一层只负责「非结构化文本 → 结构化 Invoice」，不做任何合规判断。
想接自己的 OCR 或视觉大模型，实现 BaseExtractor 即可。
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
    name = "base"

    @abstractmethod
    def extract(self, payload: Dict[str, Any]) -> Invoice:
        """payload 至少含 raw_text；也可直接给出已结构化的字段。"""


class RegexExtractor(BaseExtractor):
    """零依赖的本地抽取器，用于演示、离线运行和回归测试。"""

    name = "regex"

    def extract(self, payload: Dict[str, Any]) -> Invoice:
        text = str(payload.get("raw_text", "") or "")
        parsed = parse_text(text)

        # 显式提供的结构化字段优先级最高，便于构造测试样本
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


_LLM_PROMPT = """你是票据信息抽取器。从下面的票据文本中抽取字段，只返回 JSON 对象，不要解释。
允许字段：code(发票代码), number(发票号码), issue_date(YYYY-MM-DD), seller, seller_tax_id,
buyer, buyer_tax_id, category, amount(不含税金额,数字), tax(税额,数字), total(价税合计,数字)。
文本中没有的字段留空字符串或 0，不要编造。

票据文本：
"""


class LLMExtractor(BaseExtractor):
    """OpenAI 兼容接口的结构化抽取，使用标准库 HTTP 调用，无需安装 SDK。"""

    name = "llm"

    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        timeout: int = 20,
    ) -> None:
        self.base_url = (base_url or os.getenv("INVOICE_LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key or os.getenv("INVOICE_LLM_API_KEY", "")
        self.model = model or os.getenv("INVOICE_LLM_MODEL", "gpt-4o-mini")
        self.timeout = timeout

    def extract(self, payload: Dict[str, Any]) -> Invoice:
        if not self.api_key:
            raise ExtractorUnavailable("未配置 INVOICE_LLM_API_KEY")

        text = str(payload.get("raw_text", "") or "")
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

        invoice = Invoice.from_dict(data)
        invoice.raw_text = text
        invoice.source = str(payload.get("source", "") or "")
        invoice.issue_date = normalize_date(invoice.issue_date)
        invoice.extractor = self.name
        return invoice


def build_extractor(use_llm: bool = False) -> BaseExtractor:
    return LLMExtractor() if use_llm else RegexExtractor()
