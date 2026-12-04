"""把审核结果渲染成 Markdown 或 JSON。"""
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
