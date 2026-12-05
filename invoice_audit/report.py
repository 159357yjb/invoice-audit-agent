"""报告渲染层：把 AuditReport 变成人能读的 Markdown 或机器能读的 JSON。

【谁在用它】
    cli.py 的 --format md / json、--out 输出目录、--demo 一行摘要，
    以及 web/build_page_data.py 生成离线页面用的预生成报告。
    这一层纯输出，不参与任何判定，改文案不会影响审核结论。

【三种输出】
    to_json()       report.to_dict() 的格式化 JSON，字段与 REST 接口一致。
    to_markdown()   结论头部 + 票据摘要 + 检查明细表格 + 命中制度条款；
                    _cell() 会转义竖线和换行，避免 Markdown 表格被撑破。
    short_summary() 一行式摘要，--demo 批量跑样本时用。

【可读性细节】
    _result_label() 把「未通过 + severity」翻译成 告警 / 拦截 / 提示；
    _VERDICT_LABEL 把 pass / review / reject 翻译成中文结论。
    报告末尾固定声明「由确定性规则生成，仅供演示」，避免被当成财务决定。
"""
from __future__ import annotations

import json

from .models import AuditReport, CheckResult, Severity, Verdict

_VERDICT_LABEL = {
    Verdict.PASS: "通过",
    Verdict.REVIEW: "转人工复核",
    Verdict.REJECT: "拒绝报销",
}


def to_json(report: AuditReport, indent: int = 2) -> str:
    return json.dumps(report.to_dict(), ensure_ascii=False, indent=indent)


def _cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _result_label(item: CheckResult) -> str:
    if item.passed:
        return "通过"
    return {
        Severity.WARN: "告警",
        Severity.BLOCK: "拦截",
        Severity.INFO: "提示",
    }[item.severity]


def to_markdown(report: AuditReport) -> str:
    """生成人读的报告：结论头部、票据摘要、检查明细表、命中条款。

    表格里的标题和说明都过 _cell() 转义，防止文本中的 | 或换行
    把 Markdown 表格撑破。金额按 ¥%.2f 输出；
    末尾固定声明「由确定性规则生成，仅供演示」。
    """
    invoice = report.invoice
    lines = [
        "# 票据审核报告 · %s" % report.verdict.value.upper(),
        "",
        "- 发票号码：%s" % (invoice.number or "（缺失）"),
        "- 费用类别：%s" % (invoice.category or "（未分类）"),
        "- 价税合计：¥%.2f" % invoice.total,
        "- 抽取方式：%s" % (invoice.extractor or "unknown"),
        "- 审核结论：**%s**" % _VERDICT_LABEL[report.verdict],
        "",
        "> %s" % report.summary,
        "",
        "## 检查明细",
        "",
        "| 检查项 | 结果 | 说明 |",
        "| --- | --- | --- |",
    ]
    for item in report.checks:
        lines.append("| %s | %s | %s |" % (
            _cell(item.title), _result_label(item), _cell(item.message),
        ))

    lines += ["", "## 命中制度条款", ""]
    if not report.policy_refs:
        lines.append("未匹配到制度条款。")
    else:
        for ref in report.policy_refs:
            limit = ref.get("limit")
            limit_text = "，限额 ¥%.2f" % limit if limit is not None else ""
            lines.append(
                "- **%s %s**（相关度 %d%s）\n  %s" % (
                    ref.get("clause_id", ""),
                    ref.get("title", ""),
                    ref.get("score", 0),
                    limit_text,
                    ref.get("body", ""),
                )
            )

    lines += [
        "",
        "---",
        "",
        "生成时间：%s ｜ 本报告由确定性规则生成，仅供演示。" % report.created_at,
        "",
    ]
    return "\n".join(lines)


def short_summary(report: AuditReport) -> str:
    """一行式摘要：来源、结论、统计，以及拦截项名称。

    --demo 批量跑样本时用，方便一眼看出哪个样本被拦、为什么被拦。
    """
    blocked = [
        item.title for item in report.checks
        if not item.passed and item.severity == Severity.BLOCK
    ]
    detail = ("；拦截项：" + "、".join(blocked)) if blocked else ""
    return "%-28s %-8s %s%s" % (
        report.invoice.source or report.invoice.number,
        report.verdict.value.upper(),
        report.summary,
        detail,
    )
