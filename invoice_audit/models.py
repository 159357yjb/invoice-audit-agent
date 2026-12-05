"""核心数据结构：整个项目流转的「数据形状」都定义在这里。

【为什么先读这个文件】
    其它模块之间不传数据库行、不传 ORM 对象，只传本文件里的
    dataclass 实例。看懂 Invoice / CheckResult / AuditReport，
    就等于看懂了所有接口和 JSON 返回体的字段含义。

【三个关键对象】
    Invoice      一张待审核票据。11 个业务字段 + raw_text / source / extractor。
                 from_dict() 只接受白名单字段，防止外部输入注入任意属性；
                 金额统一 round(float(x), 2)，单位「元」。
    CheckResult  一条规则的判定结果：rule 编号、标题、passed、severity、
                 message，以及 evidence（复核时能看到「为什么判错」）。
    AuditReport  一次完整审核的产物，to_dict() 就是 REST 接口返回的裸 JSON，
                 也是页面结论卡片、Markdown 报告、流程 trace 的数据源。

【两个枚举决定了最终结论】
    Severity：INFO（通过）/ WARN（告警，转人工）/ BLOCK（拦截，拒绝）
    Verdict ：PASS / REVIEW / REJECT
    映射规则见 agent.py 与 workflow.py 的 _h_decide，两处保持一致。

【fingerprint 是什么】
    发票代码 + 号码拼串后取 SHA-256 前 16 位，作为查重指纹；
    两者都缺失时退回用票据原文算摘要。只存指纹、不存票据原文，
    所以 data/history.json 里只有虚构的代码和号码，没有业务数据。

【刻意保持通用】
    这里不对应任何具体业务系统的表结构或字段命名，方便真实系统
    按 docs/backend-contract.md 的字段别名表做映射后接入。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List


# 严重级别：规则未通过时用它区分「提醒人工看一眼」和「直接拦下」。
# 结论映射只认 BLOCK 与 WARN，INFO 代表这条检查通过。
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
        """用发票代码 + 号码生成查重指纹；两者缺失时退回原文摘要。

        取 SHA-256 十六进制的前 16 位，够演示用且不会暴露原票据内容。
        注意它只用于「同一张票是否重复报销」的判断，不是安全哈希场景，
        也没有加盐；生产系统应换成数据库唯一索引或带租户前缀的键。
        """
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
        """把外部字典安全地转成 Invoice。

        只遍历 _INVOICE_FIELDS 白名单，未知键一律丢弃（模型返回多余字段、
        业务系统带了别的命名都不会污染对象）；数值字段转 float 并保留
        两位小数，转换失败按 0 处理；其余字段转字符串并 strip。
        这是「模型输出不可信」这条原则在数据层的落点。
        """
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
    """单条规则的判定结果，是「可解释性」的最小单位。

    rule 是稳定编号（如 amount_consistency），title 给页面展示，
    passed 表示是否通过，severity 决定未通过时是 WARN 还是 BLOCK，
    message 是给人看的理由，evidence 放具体数值（期望金额、实际金额、
    超期天数等），方便财务复核时追溯「为什么判错」。
    """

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
    """一次完整审核的产物，也是所有下游的「唯一事实来源」。

    invoice      结构化后的票据（含 extractor 标记，用于判断是否真调了模型）
    checks       8 条检查明细，带 severity 与 evidence
    policy_refs  命中的制度条款，用于解释依据
    verdict      最终结论，由规则结果映射而来
    summary      一行式摘要
    created_at   不传则 __post_init__ 自动生成 UTC 时间（ISO 8601）

    to_dict() 的输出直接作为 POST /api/audit 的响应体，
    report.py 的 Markdown / JSON、页面的结论卡片都从它渲染。
    """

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
