"""报销制度条款库：给「确定性规则」提供限额和引用依据。

【注意：它和 rag.py 不是同一个东西】
    本文件解析的是 policies/sample_policy.md —— 一份**结构化条款清单**，
    每条带「关键词 / 适用类别 / 限额 / 条款正文」，供 8 条规则直接查数值，
    例如 check_category_limit 用 limit_for() 拿到某类别的报销上限。
    rag.py 解析的是 data/docs/*.md —— 一批**叙述型制度范文**，
    切成片段做向量检索，用于问答和审核说明的依据引用。
    简单说：这里给规则「算数」，那里给模型「找原文」。

【Markdown 约定】
    用二级标题分节，标题格式是「## P-001 通用费用额度」：
    第一段当条款编号，其余当标题；节内用「关键词:」「适用类别:」
    「限额:」「条款:」四种标签描述。parse_policy() 逐行解析成
    PolicyClause 列表；文件不存在或解析结果为空时用 _FALLBACK_TEXT 兜底。

【检索方式】
    retrieve() 是关键词打分：类别命中 +3，关键词每命中一个 +1，
    按分数倒序取 top_k。它不是语义检索，也不调模型，结果稳定可复现。
    limit_for() 返回该类别所有限额里最严格（最小）的一个。

【怎么替换】
    换成真实制度库或向量数据库时，只要实现 retrieve() 和 limit_for()
    两个方法，rules.py 无需改动。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import Invoice

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "policies" / "sample_policy.md"

# 制度文件缺失或解析不出条款时的兜底：至少保证有一条通用额度规则，
# 让规则引擎不会因为少一个 md 文件而崩掉或漏判。
_FALLBACK_TEXT = """## P-001 通用费用额度
关键词: 费用, 报销, 通用
适用类别: other
限额: 1000
条款: 未分类费用单笔不得超过 1000 元，超出需补充书面说明。
"""


@dataclass
class PolicyClause:
    """一条制度条款：编号、标题、检索关键词、适用类别、限额、正文。

    keywords 供 retrieve() 打分，categories 供 limit_for() 匹配类别，
    limit 是规则引擎唯一会读取的「数值」，body 用于报告里展示依据。
    """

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
    """把制度 Markdown 解析成 PolicyClause 列表。

    逐行处理：空行、一级标题（#）、引用行（>）跳过；
    遇到二级标题（##）就开启一个新条款，把「编号 标题」拆开；
    节内含冒号的行按标签写入当前条款的 keywords / categories / limit / body。
    「限额」解析失败时置 None，让规则层按「未配置限额」跳过而不是崩掉。
    解析结果为空时由 PolicyStore 用 _FALLBACK_TEXT 再解析一次兜底。
    """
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
    """制度条款的持有者，对外只暴露 retrieve() 和 limit_for()。

    文件读取发生在构造时，之后 clauses 常驻内存；制度文件改了要重启服务
    （或重建 AuditAgent）才生效。文件缺失 / 解析为空时自动使用内置兜底条款，
    保证规则引擎永远有额度可查，不会因为少一个 md 就崩掉。
    """

    def __init__(self, path: Optional[str] = None) -> None:
        target = Path(path) if path else DEFAULT_POLICY_PATH
        if target.exists():
            text = target.read_text(encoding="utf-8")
        else:
            text = _FALLBACK_TEXT
        self.clauses = parse_policy(text) or parse_policy(_FALLBACK_TEXT)

    def retrieve(self, invoice: Invoice, top_k: int = 2) -> List[Dict[str, Any]]:
        """按类别与关键词打分，返回最相关的条款（关键词检索，非语义检索）。

        打分：费用类别命中该条款的 categories → +3；
        条款 keywords 里每个词出现在「类别+购销方+票据原文」拼成的
        haystack 里 → 各 +1。分数相同的按 clause_id 排序保证稳定。
        返回的是 clause.to_dict() 再加一个 score 字段，供报告展示引用依据。
        """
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
        """返回该费用类别适用的最严格限额（数值最小的那个）。

        类别大小写不敏感；没有配置任何限额时返回 None，
        规则 check_category_limit 会按「未配置、跳过」处理并判通过，
        不会因为制度文件缺一项就把正常票据拦下来。
        """
        limits = [
            clause.limit
            for clause in self.clauses
            if clause.limit is not None
            and category
            and category.lower() in clause.categories
        ]
        return min(limits) if limits else None
