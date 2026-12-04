"""编程调用示例：python examples/demo.py"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from invoice_audit import AuditAgent  # noqa: E402
from invoice_audit.report import to_markdown  # noqa: E402


def main() -> None:
    agent = AuditAgent()
    payload = json.loads(
        (ROOT / "data" / "samples" / "normal.json").read_text(encoding="utf-8")
    )
    report = agent.audit(payload)
    print(to_markdown(report))

    print("\n# 直接传一段票据文本\n")
    custom = {
        "source": "手工输入",
        "raw_text": (
            "发票代码: 011002100111\n"
            "发票号码: 02400210011100000099\n"
            "开票日期: 2026-12-01\n"
            "购买方名称: 示例采购方\n"
            "购买方税号: 91310000MA1FL0XY2B\n"
            "销售方名称: 示例销售方\n"
            "销售方税号: 91310000MA1K8PQR7T\n"
            "费用类别: office\n"
            "金额: 943.40\n"
            "税额: 56.60\n"
            "价税合计: 1000.00"
        ),
    }
    print(to_markdown(agent.audit(custom)))


if __name__ == "__main__":
    main()
