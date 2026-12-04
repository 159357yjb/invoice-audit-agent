"""流水线编排：抽取 → 规则校验 → 制度检索 → 结论。"""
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
    """读取已报销票据的指纹来源（只含代码与号码，不含任何业务数据）。"""
    target = Path(path) if path else DEFAULT_HISTORY_PATH
    if not target.exists():
        return []
    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return list(data.get("invoices", []))
    return list(data)


class AuditAgent:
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
        try:
            invoice = self.extractor.extract(payload)
        except ExtractorUnavailable:
            # 模型不可用不应让整条链路失败，回退到本地抽取并在报告里留痕
            invoice = RegexExtractor().extract(payload)
            invoice.extractor = "regex-fallback"

        checks = self.engine.run(invoice)
        policy_refs = self.policy.retrieve(invoice, top_k=2)

        blocked = [
            item for item in checks
            if not item.passed and item.severity == Severity.BLOCK
        ]
        warned = [
            item for item in checks
            if not item.passed and item.severity == Severity.WARN
        ]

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
