"""重新生成 web/index.html 中内联的离线演示数据。

用法：python web/build_page_data.py
改过 data/samples 或 policies 后跑一次，静态页面即可同步更新。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from invoice_audit import AuditAgent  # noqa: E402
from invoice_audit.webapp import read_samples  # noqa: E402

PAGE = ROOT / "web" / "index.html"
BEGIN = "/* BEGIN DEMO DATA */"
END = "/* END DEMO DATA */"


def build() -> dict:
    samples = read_samples()
    reports = {}
    for item in samples:
        payload = {
            "source": item["name"],
            "raw_text": item["raw_text"],
        }
        # 每个样本用独立 Agent，避免查重指纹相互干扰
        report = AuditAgent().audit(payload).to_dict()
        # 页面不展示生成时间，去掉它以保证重复生成结果完全一致
        report.pop("created_at", None)
        reports[item["name"]] = report
    return {
        "samples": samples,
        "reports": reports,
    }


def main() -> int:
    html = PAGE.read_text(encoding="utf-8")
    if BEGIN not in html or END not in html:
        print("index.html 中未找到数据标记，未做修改")
        return 1

    data = build()
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    block = "%s\nwindow.DEMO_DATA = %s;\n%s" % (BEGIN, payload, END)
    pattern = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.S)
    updated, count = pattern.subn(lambda _: block, html, count=1)
    with PAGE.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(updated)
    print("已写入 %d 个样本 / %d 份报告 → %s" % (
        len(data["samples"]), len(data["reports"]), PAGE.name,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
