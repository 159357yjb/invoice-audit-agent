"""报销制度知识库。

把 Markdown 写的制度条文解析为可检索条款，提供轻量关键词检索与额度查询。
这一层刻意做成可替换的：换成向量数据库只需实现 retrieve() 和 limit_for()。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import Invoice

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "policies" / "sample_policy.md"

_FALLBACK_TEXT = """## P-001 通用费用额度
关键词: 费用, 报销, 通用
适用类别: other
限额: 1000
条款: 未分类费用单笔不得超过 1000 元，超出需补充书面说明。
"""


@dataclass
class PolicyClause:
    clause_id: str
    title: str
    keywords: List[str] = field(default_factory=list)
    categories: List[str] = field(default_factory=list)
    limit: Optional[float] = None
    body: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "title": self.title,
            "limit": self.limit,
            "body": self.body,
        }


def _split_list(value: str) -> List[str]:
    parts = re.split(r"[,，、\s]+", value.strip())
    return [part for part in parts if part]


def parse_policy(text: str) -> List[PolicyClause]:
    """解析 `## ID 标题` 分节 + `关键词:` / `适用类别:` / `限额:` / `条款:` 的 Markdown。"""
    clauses: List[PolicyClause] = []
    current: Optional[PolicyClause] = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("# ") or line.startswith("> "):
            continue

        if line.startswith("## "):
            heading = line[3:].strip()
            match = re.match(r"(\S+)\s+(.*)", heading)
            clause_id = match.group(1) if match else "P-%03d" % (len(clauses) + 1)
            title = match.group(2) if match else heading
            current = PolicyClause(clause_id=clause_id, title=title)
            clauses.append(current)
            continue

        if current is None or not re.search(r"[:：]", line):
            continue

        parts = re.split(r"\s*[:：]\s*", line, maxsplit=1)
        key = parts[0].strip()
        value = parts[1].strip() if len(parts) > 1 else ""

        if key == "关键词":
            current.keywords = _split_list(value)
        elif key == "适用类别":
            current.categories = [item.lower() for item in _split_list(value)]
        elif key == "限额":
            try:
                current.limit = float(value)
            except ValueError:
                current.limit = None
        elif key in ("条款", "正文"):
            current.body = value

    return clauses


class PolicyStore:
    def __init__(self, path: Optional[str] = None) -> None:
        target = Path(path) if path else DEFAULT_POLICY_PATH
        if target.exists():
            text = target.read_text(encoding="utf-8")
        else:
            text = _FALLBACK_TEXT
        self.clauses = parse_policy(text) or parse_policy(_FALLBACK_TEXT)

    def retrieve(self, invoice: Invoice, top_k: int = 2) -> List[Dict[str, Any]]:
        """按类别与关键词打分，返回最相关的条款。"""
        haystack = " ".join(
            [invoice.category, invoice.seller, invoice.buyer, invoice.raw_text]
        ).lower()
        scored = []
        for clause in self.clauses:
            score = 0
            if invoice.category and invoice.category.lower() in clause.categories:
                score += 3
            score += sum(1 for kw in clause.keywords if kw.lower() in haystack)
            if score > 0:
                scored.append((score, clause))
        scored.sort(key=lambda item: (-item[0], item[1].clause_id))
        return [
            {**clause.to_dict(), "score": score}
            for score, clause in scored[:top_k]
        ]

    def limit_for(self, category: str) -> Optional[float]:
        """返回该费用类别适用的最严格限额。"""
        limits = [
            clause.limit
            for clause in self.clauses
            if clause.limit is not None
            and category
            and category.lower() in clause.categories
        ]
        return min(limits) if limits else None
