"""确定性规则引擎：整个项目唯一有「判定权」的地方。

【为什么结论不交给模型】
    财务审核要求可复现、可审计、能写单元测试。模型只负责把票据读成
    Invoice，这里的 8 个纯函数根据字段算出 CheckResult，
    agent.py / workflow.py 再按 severity 映射成最终结论。
    模型输出（哪怕是幻觉字段）最多影响输入，不会直接说 pass 或 reject。

【8 条规则（按 RULES 元组顺序执行）】
    1. required_fields    必填字段齐全？缺一个即 BLOCK
    2. amount_consistency 金额 + 税额 ≈ 价税合计？容差 0.02 元，超出 BLOCK
    3. tax_rate           推算税率是否落在常见税率集合？偏离 WARN
    4. issue_date         日期可解析、不晚于今天、不超过 90 天？超期 WARN
    5. tax_id             购销方税号是否为 18 位合法字符集？可疑 WARN
    6. duplicate          指纹是否已存在于历史库？命中 BLOCK
    7. category_limit     是否超过制度里该类别的限额？超出 BLOCK
    8. policy_match       能否匹配到制度条款？匹配不到 WARN

【severity → verdict 的映射（agent.py 与 workflow.py 各实现一次，保持一致）】
    存在未通过的 BLOCK → reject（拒绝报销）
    没有 BLOCK、但有 WARN → review（转人工复核）
    全部通过           → pass
    INFO 表示「通过」，不影响结论。

【查重指纹为什么只在内存里】
    RuleEngine.seen 是启动时从 data/history.json 初始化的集合，
    check_duplicate 通过后会把本次指纹 add 进去。因此同一进程内
    反复审核同一张票会从 pass 变成 reject；POST /api/reset 会重建
    引擎把它清空。这是演示实现，生产必须换成数据库 + 唯一索引。

【怎么加新规则】
    写一个 check_xxx(invoice, ctx) -> CheckResult 函数，
    _ok() / _problem() 两个小工具负责统一构造结果（后者附带 evidence），
    再把函数名加进 RULES 元组即可；顺序决定报告里的展示顺序。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from .models import CheckResult, Invoice, Severity
from .policy import PolicyStore

COMMON_TAX_RATES = (0.0, 0.01, 0.03, 0.05, 0.06, 0.09, 0.13)
USCC_CHARSET = set("0123456789ABCDEFGHJKLMNPQRTUWXY")
# 浮点金额勾稽容差 2 分钱。跨语言接入（Java BigDecimal）时，
# 建议统一按「分」为整数传输，或在业务侧再复算一次勾稽。
AMOUNT_TOLERANCE = 0.02
DEFAULT_MAX_AGE_DAYS = 90

# 与 MySQL serverTimezone=Asia/Shanghai 及前端保持一致的固定 +08:00 时区
CN_TZ = timezone(timedelta(hours=8))


def business_today() -> date:
    """当前业务日期（Asia/Shanghai）。每次 run() 调用时求值，避免长驻进程冻结日期。"""
    return datetime.now(CN_TZ).date()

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
    """金额勾稽：不含税金额 + 税额 应等于 价税合计。

    两边都先 round 到 2 位再比，差值超过 0.02 元判 BLOCK。
    evidence 里带上期望值、实际值和差值，财务复核时能直接看到差在哪。
    """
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
    """查重：指纹命中历史库就 BLOCK，未命中则把指纹加入内存集合。

    这个函数有**副作用**：ctx.seen 会在通过后新增本次指纹。
    所以同一进程里重复审核同一张票，第二次会判重复报销；
    POST /api/reset 重建 RuleEngine 后才会恢复。生产实现应改为
    数据库唯一索引 + 事务，不能依赖进程内存。
    """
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


# 执行顺序 = 报告里的展示顺序。全部是纯函数（除 check_duplicate 会
# 往 ctx.seen 写指纹外，都不带副作用），所以能逐条写单元测试。
# 加新规则时把函数加进这个元组即可，RuleEngine.run 会自动执行。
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
        # 仅作为测试注入的「固定今天」；未注入时由 run() 每次动态取 business_today()
        self.fixed_today = today
        # 兼容旧属性：保留构造当天的系统日期，但 run() 绝不使用它
        self.today = today or date.today()
        self.max_age_days = max_age_days
        # 查重指纹库：从 history.json 载入的初始集合，只存活于本进程。
        # check_duplicate 会把新票据的指纹 add 进来，因此反复审核同一张票
        # 会从 pass 变成 reject；POST /api/reset 重建引擎后才恢复。
        self.seen: Set[str] = set()
        for item in history or ():
            probe = Invoice.from_dict({
                "code": item.get("code", ""),
                "number": item.get("number", ""),
                "raw_text": item.get("raw_text", ""),
            })
            self.seen.add(probe.fingerprint())

    def run(self, invoice: Invoice) -> List[CheckResult]:
        """顺序执行 RULES 里的全部规则，返回检查明细列表。

        RuleContext 把制度库、查重集合、今天、时效阈值打包传给每条规则；
        规则之间通过这个 ctx 共享状态（主要是查重指纹）。
        这里只产出明细，不判最终结论 —— 映射在 agent.py / workflow.py。
        """
        effective_today = self.fixed_today or business_today()
        ctx = RuleContext(self.policy, self.seen, effective_today, self.max_age_days)
        return [rule(invoice, ctx) for rule in RULES]
