"""审核流水线编排（整个 AI 服务的「总控开关」）。

【在链路里的位置】
    CLI / Web 服务 / 工作流引擎
            │  传入 payload（至少含 raw_text 票据文本）
            ▼
       AuditAgent.audit()   ← 本文件
            │
            ├─ extractor：非结构化文本 → Invoice 结构化对象
            ├─ rules    ：8 条确定性规则 → List[CheckResult]
            ├─ policy   ：关键词检索 → 命中的制度条款
            └─ 结论映射：block → reject / warn → review / 否则 pass
            │
            ▼
       AuditReport（报告 / JSON / Web 页面都消费它）

【最重要的设计取舍】
    最终结论不由大模型给出。模型只负责「把票据读成字段」，
    pass / review / reject 完全由 rules.py 的检查结果算出来，
    这样同一份票据重复审核结果一致、可写单元测试、可向财务解释。

【降级与留痕】
    配置了 LLM 但模型不可用（网络、密钥、返回格式异常）时，
    extractor 抛 ExtractorUnavailable，这里回退到正则抽取，
    并把 invoice.extractor 标成 regex-fallback 写进报告，
    避免「悄悄降级却看不出来」。页面上看「抽取方式」即可验证是否真调了模型。

【数据从哪来】
    - 制度条款：policies/sample_policy.md（PolicyStore 读取）
    - 查重历史：data/history.json（只含虚构发票代码与号码）
    - 历史指纹与本次新增的指纹都只存在 RuleEngine 的内存集合里，重启即清空

【与其他模块的关系】
    webapp.py 启动时会创建一个 AuditAgent 实例挂在 server 上；
    workflow.py 的 _h_extract / _h_rules / _h_decide 直接复用它的
    extractor / engine / policy 三个成员，保证单票审核与流程审核结论一致。
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from .extractor import (
    BaseExtractor,
    ExtractorUnavailable,
    RegexExtractor,
    build_extractor,
)
from .models import AuditReport, Severity, Verdict
from .policy import PolicyStore
from .rules import DEFAULT_MAX_AGE_DAYS, RuleEngine

DEFAULT_HISTORY_PATH = Path(__file__).resolve().parent.parent / "data" / "history.json"


def load_history(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """读取已报销票据的指纹来源（只含代码与号码，不含任何业务数据）。

    参数 path 为空时读仓库里的 data/history.json；CLI 的 --history
    可以指向外部文件。兼容两种 JSON 形状：直接是数组，或 {"invoices": [...]}。
    文件不存在时返回空列表（不是报错），保证没有历史库也能跑审核。
    注意这里只提供「初始指纹」，运行期间新增的指纹由 check_duplicate
    加进 RuleEngine.seen 内存集合，不会写回这个文件。
    """
    target = Path(path) if path else DEFAULT_HISTORY_PATH
    if not target.exists():
        return []
    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return list(data.get("invoices", []))
    return list(data)


class AuditAgent:
    """一次审核所需能力的持有者（不是会自主决策的 Agent）。

    构造时准备好三样东西：PolicyStore（制度）、RuleEngine（规则 + 查重库）、
    extractor（正则或 LLM）。workflow.py 会直接复用这三个成员，
    保证「单票审核」和「流程审核」走的是同一套判定逻辑。

    参数：
        use_llm        True 用模型抽取，False 用正则（默认，离线可跑）
        policy_path    自定义制度 Markdown；为空读 policies/sample_policy.md
        history_path   自定义查重指纹 JSON；为空读 data/history.json
        today          注入「今天」，方便测试时效规则时固定日期
        max_age_days   报销时效天数，默认 90
        extractor      可注入自定义抽取器（如接 OCR），便于替换与单测
    """

    def __init__(
        self,
        use_llm: bool = False,
        policy_path: Optional[str] = None,
        history_path: Optional[str] = None,
        today: Optional[date] = None,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
        extractor: Optional[BaseExtractor] = None,
    ) -> None:
        self.policy = PolicyStore(policy_path)
        self.engine = RuleEngine(
            policy=self.policy,
            history=load_history(history_path),
            today=today,
            max_age_days=max_age_days,
        )
        self.extractor = extractor or build_extractor(use_llm)

    def audit(self, payload: Dict[str, Any]) -> AuditReport:
        """执行一次完整审核，返回可序列化的 AuditReport。

        步骤：抽取 → 8 条规则 → 制度检索 → 按 severity 映射结论 → 组装报告。
        payload 至少要有 raw_text；也可以直接给结构化字段覆盖抽取结果。
        结论映射（与 workflow._h_decide 保持一致）：
            有未通过的 BLOCK → reject；没有 BLOCK 但有 WARN → review；否则 pass。
        """
        try:
            invoice = self.extractor.extract(payload)
        except ExtractorUnavailable:
            # 模型不可用不应让整条链路失败，回退到本地抽取并在报告里留痕
            invoice = RegexExtractor().extract(payload)
            invoice.extractor = "regex-fallback"

        checks = self.engine.run(invoice)
        policy_refs = self.policy.retrieve(invoice, top_k=2)

        # 只统计「未通过」的检查项：通过的项 severity 是 INFO，不参与结论。
        # BLOCK 优先于 WARN，所以下面先判 blocked 再判 warned。
        blocked = [
            item for item in checks
            if not item.passed and item.severity == Severity.BLOCK
        ]
        warned = [
            item for item in checks
            if not item.passed and item.severity == Severity.WARN
        ]

        # 结论映射：有拦截 → 拒绝；只有告警 → 转人工；否则通过。
        # 这段是纯代码分支，模型输出不参与，保证可复现、可审计。
        if blocked:
            verdict = Verdict.REJECT
            conclusion = "拒绝报销"
        elif warned:
            verdict = Verdict.REVIEW
            conclusion = "转人工复核"
        else:
            verdict = Verdict.PASS
            conclusion = "通过"

        summary = "共 %d 项检查，%d 项拦截、%d 项告警，结论：%s。" % (
            len(checks), len(blocked), len(warned), conclusion,
        )
        return AuditReport(
            invoice=invoice,
            checks=checks,
            policy_refs=policy_refs,
            verdict=verdict,
            summary=summary,
        )
