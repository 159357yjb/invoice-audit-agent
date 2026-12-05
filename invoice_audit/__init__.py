"""invoice-audit-agent：可解释的报销票据审核服务（Python 标准库实现）。

【建议的阅读顺序（从数据到服务）】
    1. models.py     先看数据形状：Invoice / CheckResult / AuditReport
    2. policy.py     制度条款怎么解析、限额怎么查（给规则算数用）
    3. extractor.py  票据文本怎么变成 Invoice（正则 / LLM 两条路）
    4. rules.py      8 条确定性规则，以及 severity 如何影响结论
    5. agent.py      把上面四步串成一次审核的流水线
    6. rag.py        文档切片 → 向量 → 检索 → 带引用的问答
    7. workflow.py   JSON 定义的可暂停流程、节点分派与人工复核
    8. report.py     Markdown / JSON 报告渲染
    9. webapp.py     REST 契约 v1 的全部接口（含 CORS 与模式切换）
   10. cli.py       命令行与 Web 服务启动入口

【一条主线】
    模型只生产信息（抽取字段、检索依据、写说明），
    最终 pass / review / reject 永远由 rules.py 的确定性规则算出。
    所有降级（模型不可用、向量服务不可用、生成失败）都会在报告或
    trace 里留下标记，不会静默发生。

【三端架构里的定位】
    本包是「Python AI 服务」，监听 8000；浏览器不直接访问它，
    而是访问 Java 网关 8080，由网关用 HTTP 转发到这里。
    详见 docs/backend-contract.md 与 docs/technical-design.md。
"""

from .agent import AuditAgent
from .models import AuditReport, CheckResult, Invoice, Severity, Verdict
from .policy import PolicyStore
from .rules import RuleEngine

__version__ = "0.1.0"

__all__ = [
    "AuditAgent",
    "AuditReport",
    "CheckResult",
    "Invoice",
    "Severity",
    "Verdict",
    "PolicyStore",
    "RuleEngine",
]
