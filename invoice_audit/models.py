"""核心数据结构。

这里只描述通用票据概念，不对应任何具体业务系统的表结构或字段命名。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List


class Severity(str, Enum):
    INFO = "info"
    WARN = "warn"
    BLOCK = "block"


class Verdict(str, Enum):
    PASS = "pass"
    REVIEW = "review"
    REJECT = "reject"


_INVOICE_FIELDS = (
    "code", "number", "issue_date", "seller", "seller_tax_id",
    "buyer", "buyer_tax_id", "category", "amount", "tax", "total",
    "raw_text", "source",
)
_NUMERIC_FIELDS = ("amount", "tax", "total")


@dataclass
class Invoice:
    """一张待审核的票据。金额单位为元，保留两位小数。"""

    code: str = ""
    number: str = ""
    issue_date: str = ""
    seller: str = ""
    seller_tax_id: str = ""
    buyer: str = ""
    buyer_tax_id: str = ""
    category: str = ""
    amount: float = 0.0
    tax: float = 0.0
    total: float = 0.0
    raw_text: str = ""
    source: str = ""
    extractor: str = ""

    def fingerprint(self) -> str:
        """用发票代码 + 号码生成查重指纹；两者缺失时退回原文摘要。"""
        code, number = self.code.strip(), self.number.strip()
        if code or number:
            basis = code + "|" + number
        else:
            basis = (self.raw_text or "").strip()
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "number": self.number,
            "issue_date": self.issue_date,
            "seller": self.seller,
            "seller_tax_id": self.seller_tax_id,
            "buyer": self.buyer,
            "buyer_tax_id": self.buyer_tax_id,
            "category": self.category,
            "amount": self.amount,
            "tax": self.tax,
            "total": self.total,
            "source": self.source,
            "extractor": self.extractor,
            "fingerprint": self.fingerprint(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Invoice":
        """只接受白名单字段，避免外部输入注入任意属性。"""
        clean: Dict[str, Any] = {}
        for key in _INVOICE_FIELDS:
            if key not in data or data[key] is None:
                continue
            value = data[key]
            if key in _NUMERIC_FIELDS:
                try:
                    value = round(float(value), 2)
                except (TypeError, ValueError):
                    value = 0.0
            else:
                value = str(value).strip()
            clean[key] = value
        return cls(**clean)


@dataclass
class CheckResult:
    """单条规则的判定结果。"""

    rule: str
    title: str
    passed: bool
    severity: Severity
    message: str
    evidence: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule": self.rule,
            "title": self.title,
            "passed": self.passed,
            "severity": self.severity.value,
            "message": self.message,
            "evidence": self.evidence,
        }


@dataclass
class AuditReport:
    """一次完整审核的产物。"""

    invoice: Invoice
    checks: List[CheckResult]
    policy_refs: List[Dict[str, Any]]
    verdict: Verdict
    summary: str
    created_at: str = ""

    def __post_init__(self) -> None:
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "created_at": self.created_at,
            "verdict": self.verdict.value,
            "summary": self.summary,
            "invoice": self.invoice.to_dict(),
            "checks": [item.to_dict() for item in self.checks],
            "policy_refs": self.policy_refs,
        }
