"""命令行入口：既能批量跑报告，也能启动 Web 服务。

【常用命令】
    python -m invoice_audit.cli --demo                 批量跑 6 个样本，各打印一行结论
    python -m invoice_audit.cli --input data/samples/normal.json --format md
    python -m invoice_audit.cli --demo --out reports   生成 reports/*.md（已被 git 忽略）
    python -m invoice_audit.cli --serve --port 8000    启动 REST 服务（AI 侧 8000）
    python -m invoice_audit.cli --serve --llm          启动并用模型抽取（也可用 .env）

【两件容易被忽略的小事】
    1) load_dotenv()：仓库只提供 .env.example，真实的 .env 由使用者自己建、
       已被 .gitignore 忽略。这里用标准库逐行读 KEY=VALUE 注入环境变量，
       且「shell 里已有的变量优先」，避免文件覆盖手动设置的值。
    2) --host 只默认绑 127.0.0.1。服务没有认证、没有限流，
       一旦绑到非回环地址就会打印警告；不要把它直接暴露到公网。

【参数怎么影响判定】
    --llm        → 换 LLMExtractor（模型抽取）
    --policy     → 换自定义制度 Markdown
    --history    → 换自定义查重指纹文件
    --max-age-days → 改开票时效阈值（默认 90 天）
    这些参数最终都传给 AuditAgent，Web 模式则由 .env 与页面上的模式开关控制。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import List, Optional

from .agent import AuditAgent
from .report import short_summary, to_json, to_markdown
from .rules import DEFAULT_MAX_AGE_DAYS

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = ROOT / "data" / "samples" / "normal.json"


def load_dotenv(path: Optional[Path] = None) -> int:
    """用标准库把 .env 的 KEY=VALUE 读进环境变量。

    仓库只提供 .env.example，真实 .env 由使用方自行创建且已被 git 忽略。
    shell 里已存在的变量优先，不被文件覆盖。返回实际注入的条数。
    """
    env_path = Path(path) if path else ROOT / ".env"
    if not env_path.is_file():
        return 0
    loaded = 0
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not key or key in os.environ:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ[key] = value
        loaded += 1
    return loaded


def _collect(path: Path) -> List[Path]:
    """--input 既可以是单个 JSON 文件，也可以是装着样本 JSON 的目录。

    目录按文件名排序，保证 --demo 的输出顺序稳定。
    """
    if path.is_dir():
        return sorted(path.glob("*.json"))
    return [path]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="invoice-audit",
        description="可解释的 AI 报销票据审核 Agent",
    )
    parser.add_argument("--input", default=str(DEFAULT_INPUT), help="票据 JSON 文件或目录")
    parser.add_argument("--format", choices=("md", "json"), default="md", help="输出格式")
    parser.add_argument("--out", default="", help="输出目录；不填则打印到终端")
    parser.add_argument("--llm", action="store_true", help="启用 OpenAI 兼容模型抽取")
    parser.add_argument("--policy", default="", help="自定义制度 Markdown 路径")
    parser.add_argument("--history", default="", help="自定义历史票据指纹文件")
    parser.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS, help="报销时效（天）")
    parser.add_argument("--demo", action="store_true", help="依次跑全部样本并打印一行结论")
    parser.add_argument("--serve", action="store_true", help="启动本地 Web 演示页")
    parser.add_argument("--host", default="127.0.0.1", help="Web 服务监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8000, help="Web 服务端口")
    parser.add_argument(
        "--cors-origin", default="*",
        help="允许跨域访问页面的来源，逗号分隔；默认 * 便于本地演示，正式部署请填具体域名",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """解析参数：--serve 走 Web 服务，否则逐个票据文件跑审核并输出报告。

    先把 stdout 尽量切成 UTF-8，避免 Windows 终端打印中文报告时乱码；
    单个样本文件读不出来只跳过它，不影响批量任务继续跑。
    --demo 只打印一行摘要，不生成报告文件；--out 才写磁盘。
    """
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass

    load_dotenv()
    args = build_parser().parse_args(argv)
    if args.serve:
        # 延迟导入：跑离线报告时完全不需要加载 Web 服务相关模块。
        # 默认只绑回环地址；绑到别的地址会打印告警，因为服务没有认证。
        from .webapp import serve
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            print("警告：监听非回环地址会暴露无认证接口，请确认处于可信网络内。")
        return serve(args.host, args.port, args.cors_origin)

    input_path = ROOT / "data" / "samples" if args.demo else Path(args.input)
    files = _collect(input_path)
    if not files:
        print("未找到票据样本：%s" % input_path)
        return 1

    agent = AuditAgent(
        use_llm=args.llm,
        policy_path=args.policy or None,
        history_path=args.history or None,
        max_age_days=args.max_age_days,
    )
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    for file_path in files:
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print("跳过 %s：%s" % (file_path.name, exc))
            continue
        payload.setdefault("source", file_path.name)
        report = agent.audit(payload)

        if args.demo:
            print(short_summary(report))
            continue

        text = to_json(report) if args.format == "json" else to_markdown(report)
        if out_dir:
            suffix = ".json" if args.format == "json" else ".md"
            target = out_dir / (file_path.stem + suffix)
            target.write_text(text, encoding="utf-8")
            print("[写入] %s" % target)
        else:
            print(text)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
