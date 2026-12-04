"""确定性规则引擎。

LLM 负责把票据变成结构化数据，判定则全部交给这里的可测试规则。
每条规则返回一个 CheckResult，附带可供复核的 evidence。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Set

from .models import CheckResult, Invoice, Severity
from .policy import PolicyStore

COMMON_TAX_RATES = (0.0, 0.01, 0.03, 0.05, 0.06, 0.09, 0.13)
USCC_CHARSET = set("0123456789ABCDEFGHJKLMNPQRTUWXY")
AMOUNT_TOLERANCE = 0.02
DEFAULT_MAX_AGE_DAYS = 90

_REQUIRED = (
    ("code", "发票代码"),
    ("number", "发票号码"),
    ("issue_date", "开票日期"),
    ("buyer", "购买方名称"),
    ("seller", "销售方名称"),
    ("amount", "不含税金额"),
    ("total", "价税合计"),
)


class RuleContext:
    def __init__(
        self,
        policy: PolicyStore,
        seen: Set[str],
        today: date,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    ) -> None:
        self.policy = policy
        self.seen = seen
        self.today = today
        self.max_age_days = max_age_days


def _ok(rule: str, title: str, message: str, **evidence: Any) -> CheckResult:
    return CheckResult(rule, title, True, Severity.INFO, message, dict(evidence))


def _problem(
    rule: str,
    title: str,
    severity: Severity,
    message: str,
    **evidence: Any,
) -> CheckResult:
    return CheckResult(rule, title, False, severity, message, dict(evidence))


def check_required_fields(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    missing = []
    for key, label in _REQUIRED:
        value = getattr(invoice, key)
        if isinstance(value, float):
            if value == 0:
                missing.append(label)
        elif not str(value).strip():
            missing.append(label)
    if missing:
        return _problem(
            "required_fields", "必填字段", Severity.BLOCK,
            "缺少关键字段：" + "、".join(missing), missing=missing,
        )
    return _ok("required_fields", "必填字段", "关键字段齐全")


def check_amount_consistency(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    expected = round(invoice.amount + invoice.tax, 2)
    delta = round(abs(expected - invoice.total), 2)
    if delta > AMOUNT_TOLERANCE:
        return _problem(
            "amount_consistency", "金额一致性", Severity.BLOCK,
            "%.2f + %.2f = %.2f，与价税合计 %.2f 不符" % (
                invoice.amount, invoice.tax, expected, invoice.total,
            ),
            amount=invoice.amount, tax=invoice.tax,
            expected=expected, total=invoice.total, delta=delta,
        )
    return _ok(
        "amount_consistency", "金额一致性",
        "%.2f + %.2f = %.2f" % (invoice.amount, invoice.tax, invoice.total),
    )


def check_tax_rate(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    if invoice.amount <= 0:
        return _problem(
            "tax_rate", "税率合理性", Severity.WARN,
            "不含税金额为 0，无法推算税率",
        )
    rate = invoice.tax / invoice.amount
    nearest = min(COMMON_TAX_RATES, key=lambda item: abs(item - rate))
    if abs(nearest - rate) > 0.005:
        return _problem(
            "tax_rate", "税率合理性", Severity.WARN,
            "推算税率 %.2f%%，不在常见税率内，需人工确认" % (rate * 100),
            rate=round(rate, 4), nearest=nearest,
        )
    return _ok(
        "tax_rate", "税率合理性",
        "推算税率 %.2f%%，落在常见税率内" % (rate * 100),
        rate=round(rate, 4),
    )


def check_issue_date(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    try:
        issued = date.fromisoformat(invoice.issue_date)
    except (ValueError, TypeError):
        return _problem(
            "issue_date", "开票时效", Severity.BLOCK,
            "开票日期无法解析：%r" % invoice.issue_date,
            issue_date=invoice.issue_date,
        )
    if issued > ctx.today:
        return _problem(
            "issue_date", "开票时效", Severity.BLOCK,
            "开票日期 %s 晚于当前日期" % issued.isoformat(),
            issue_date=issued.isoformat(), today=ctx.today.isoformat(),
        )
    age = (ctx.today - issued).days
    if age > ctx.max_age_days:
        return _problem(
            "issue_date", "开票时效", Severity.WARN,
            "开票已 %d 天，超过 %d 天报销时效" % (age, ctx.max_age_days),
            age_days=age, max_age_days=ctx.max_age_days,
        )
    return _ok(
        "issue_date", "开票时效",
        "开票日期 %s，未超过 %d 天" % (issued.isoformat(), ctx.max_age_days),
        age_days=age,
    )


def check_tax_id(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    invalid = []
    for label, value in (
        ("购买方", invoice.buyer_tax_id),
        ("销售方", invoice.seller_tax_id),
    ):
        if not value:
            continue
        code = value.strip().upper()
        if len(code) != 18 or any(char not in USCC_CHARSET for char in code):
            invalid.append(label)
    if invalid:
        return _problem(
            "tax_id", "纳税人识别号", Severity.WARN,
            "%s 税号格式可疑，需人工核对" % "、".join(invalid),
            invalid_parties=invalid,
        )
    return _ok("tax_id", "纳税人识别号", "购销方税号格式正确")


def check_duplicate(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    fingerprint = invoice.fingerprint()
    if fingerprint in ctx.seen:
        return _problem(
            "duplicate", "重复报销", Severity.BLOCK,
            "指纹 %s 已存在于历史票据库，疑似重复报销" % fingerprint,
            fingerprint=fingerprint,
        )
    ctx.seen.add(fingerprint)
    return _ok(
        "duplicate", "重复报销",
        "指纹 %s 未命中历史库" % fingerprint, fingerprint=fingerprint,
    )


def check_category_limit(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    limit = ctx.policy.limit_for(invoice.category)
    if limit is None:
        return _ok(
            "category_limit", "制度额度",
            "类别 %r 未配置限额，跳过" % (invoice.category or "未分类"),
        )
    if invoice.total > limit:
        return _problem(
            "category_limit", "制度额度", Severity.BLOCK,
            "%s 类 %.2f 元超过限额 %.2f 元" % (
                invoice.category, invoice.total, limit,
            ),
            category=invoice.category, total=invoice.total, limit=limit,
        )
    return _ok(
        "category_limit", "制度额度",
        "%.2f 元未超过 %s 类限额 %.2f 元" % (
            invoice.total, invoice.category, limit,
        ),
        limit=limit,
    )


def check_policy_match(invoice: Invoice, ctx: RuleContext) -> CheckResult:
    refs = ctx.policy.retrieve(invoice, top_k=1)
    if not refs:
        return _problem(
            "policy", "制度条款", Severity.WARN,
            "未匹配到任何制度条款，建议人工确认费用归类",
        )
    return _ok(
        "policy", "制度条款",
        "命中条款 %s %s" % (refs[0]["clause_id"], refs[0]["title"]),
        clause_id=refs[0]["clause_id"],
    )


RULES = (
    check_required_fields,
    check_amount_consistency,
    check_tax_rate,
    check_issue_date,
    check_tax_id,
    check_duplicate,
    check_category_limit,
    check_policy_match,
)


class RuleEngine:
    """按固定顺序执行全部规则，并维护查重指纹库。"""

    def __init__(
        self,
        policy: Optional[PolicyStore] = None,
        history: Optional[Iterable[Dict[str, Any]]] = None,
        today: Optional[date] = None,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    ) -> None:
        self.policy = policy or PolicyStore()
        self.today = today or date.today()
        self.max_age_days = max_age_days
        self.seen: Set[str] = set()
        for item in history or ():
            probe = Invoice.from_dict({
                "code": item.get("code", ""),
                "number": item.get("number", ""),
                "raw_text": item.get("raw_text", ""),
            })
            self.seen.add(probe.fingerprint())

    def run(self, invoice: Invoice) -> List[CheckResult]:
        ctx = RuleContext(self.policy, self.seen, self.today, self.max_age_days)
        return [rule(invoice, ctx) for rule in RULES]
