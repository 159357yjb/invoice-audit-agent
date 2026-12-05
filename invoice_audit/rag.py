"""检索增强层（RAG）：制度文档 → 切片 → 向量 → 检索 → 带引用的答案。

【一条完整的数据流】
    data/docs/*.md（4 篇合成制度范文，可用 INVOICE_DOC_DIR 指向外部真实文档）
        │ split_document()：按 Markdown 标题分节，长段落再按 260 字滑窗切
        ▼
    Chunk（chunk_id / doc_id / 标题 / 小节 / 原文），仓库自带语料当前切成 21 片
        │ embedder.embed(小节标题重复两次 + 正文) → 向量，索引只放内存
        ▼
    VectorStore.search()：查询词同样向量化，余弦相似度排序取 Top-3
        │
        ├─→ workflow.py 的 rag 节点：把命中片段作为审核说明的依据
        └─→ RAGEngine.answer()：拼进提示词 → 模型生成答案 + 返回原文片段

【两种 embedder，第二条是真语义向量】
    LocalEmbedder   词频哈希，256 维；中文取单字 + 相邻二元组，
                    只做词面匹配，零依赖、离线可跑，标 local-hash。
    RemoteEmbedder  OpenAI 兼容 /embeddings，标准库 urllib 直连，
                    标 openai-embeddings；对话模型和向量模型往往是两个服务，
                    所以单独支持 INVOICE_EMBEDDING_* 一组配置。
    远程失败时 RAGEngine 会整体换回 LocalEmbedder 并标 local-fallback，
    且 build_from_dir() 发现索引为空会打印告警，不让知识库静默变空。

【答案的三级模式（answer() 返回的 mode 字段）】
    llm                  检索片段 + 提示词 → 模型生成，句末要求标条款编号
    extractive           未启用模型时，直接把 Top-3 原文摘出来列成清单
    extractive-fallback  模型生成失败时回退到抽取式，并带上失败原因
    no-hit               检索不到任何片段，明确建议转人工，不编造答案
    无论哪种模式，sources 都返回 chunk_id / section / text / score，
    页面可逐条核对原文 —— 这就是「引用溯源」。

【环境变量】
    INVOICE_DOC_DIR            外部语料目录（真实制度不必进公开仓库）
    INVOICE_EMBEDDING_BASE_URL / _API_KEY / _MODEL   独立向量服务
    INVOICE_LLM_*              对话模型，用于 chat_completion() 生成答案
    未单独配置向量服务时，可沿用对话模型的端点与密钥。

【局限】
    没有 rerank、混合检索、向量库持久化；每次启动全量重建索引，
    重启会重新调用 embedding 接口。所有语料均为合成范文。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
DOC_DIR = ROOT / "data" / "docs"
LOCAL_DIM = 256


def default_doc_dir() -> Path:
    """语料目录。

    默认用仓库内的合成演示文档；通过 INVOICE_DOC_DIR 可指向仓库外的真实制度文档，
    这样真实知识库不必（也绝不应该）提交到公开仓库。
    """
    configured = os.getenv("INVOICE_DOC_DIR", "").strip()
    return Path(configured).expanduser() if configured else DOC_DIR


def remote_embedding_enabled() -> bool:
    """是否具备调用远程 embedding 的条件。

    对话模型与向量模型往往是两个不同的服务，这里允许单独配置；
    显式指定 embedding 端点时可以是无需密钥的本地服务。
    """
    return bool(
        os.getenv("INVOICE_EMBEDDING_BASE_URL")
        or os.getenv("INVOICE_EMBEDDING_API_KEY")
        or os.getenv("INVOICE_LLM_API_KEY")
    )


class EmbeddingUnavailable(Exception):
    """远程向量服务不可用，调用方应回退到本地向量。"""


def tokenize(text: str) -> List[str]:
    """轻量分词：英文数字按词，中文取单字与相邻二元组。

    没有引入 jieba 等分词库（项目坚持零第三方依赖）。中文同时保留
    单字和二元组，既能匹配「餐」「费」也能匹配「餐费」「差旅」，
    让本地哈希向量在没有语义模型时也具备基本的词面召回能力。
    """
    lowered = (text or "").lower()
    tokens = list(re.findall(r"[a-z0-9_]+", lowered))
    for segment in re.findall(r"[\u4e00-\u9fff]+", lowered):
        tokens.extend(segment)
        tokens.extend(segment[i:i + 2] for i in range(len(segment) - 1))
    return tokens


def cosine(left: List[float], right: List[float]) -> float:
    """余弦相似度：点积除以两个向量模长，结果约在 -1~1 之间。

    两种 embedder 的向量维度不同（本地 256 维 / 远程常见 1024 维），
    但每次检索用的都是同一个 embedder，维度一致；这里取 min(len)
    只是为了异常情况下不越界。分母为 0 时按 1.0 处理，避免除零。
    """
    size = min(len(left), len(right))
    if not size:
        return 0.0
    dot = sum(left[i] * right[i] for i in range(size))
    norm_l = math.sqrt(sum(value * value for value in left)) or 1.0
    norm_r = math.sqrt(sum(value * value for value in right)) or 1.0
    return dot / (norm_l * norm_r)


class LocalEmbedder:
    """基于词频哈希的本地向量，只做词面相似，不依赖任何第三方包。"""

    name = "local-hash"

    def embed(self, text: str) -> List[float]:
        vector = [0.0] * LOCAL_DIM
        for token in tokenize(text):
            bucket = int(hashlib.md5(token.encode("utf-8")).hexdigest()[:8], 16) % LOCAL_DIM
            vector[bucket] += 1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]


class RemoteEmbedder:
    """OpenAI 兼容的 /embeddings，用标准库 HTTP 调用，无需 SDK。"""

    name = "openai-embeddings"

    def __init__(
        self,
        base_url: str = "",
        api_key: Optional[str] = None,
        model: str = "",
        timeout: int = 20,
    ) -> None:
        # 向量服务可与对话模型分开配置；都不填时沿用对话模型端点
        self.base_url = (
            base_url
            or os.getenv("INVOICE_EMBEDDING_BASE_URL", "")
            or os.getenv("INVOICE_LLM_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        if api_key is None:
            api_key = os.getenv("INVOICE_EMBEDDING_API_KEY") or os.getenv("INVOICE_LLM_API_KEY", "")
        self.api_key = api_key
        self.model = model or os.getenv("INVOICE_EMBEDDING_MODEL", "text-embedding-3-small")
        self.timeout = timeout
        # 本地 Ollama / vLLM 通常不需要密钥，但必须显式指定端点才允许匿名调用
        self._explicit_endpoint = bool(base_url or os.getenv("INVOICE_EMBEDDING_BASE_URL"))

    def embed(self, text: str) -> List[float]:
        if not self.api_key and not self._explicit_endpoint:
            raise EmbeddingUnavailable("未配置 embedding 密钥或独立端点")
        body = {"model": self.model, "input": text}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = urllib.request.Request(
            self.base_url + "/embeddings",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = json.loads(response.read().decode("utf-8"))
            vector = raw["data"][0]["embedding"]
            if not isinstance(vector, list) or not vector:
                raise ValueError("空向量")
            return [float(value) for value in vector]
        except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise EmbeddingUnavailable("向量化失败: %s" % exc) from exc


@dataclass
class Chunk:
    """一段可检索的文档切片，保留出处便于结论溯源。"""

    chunk_id: str
    doc_id: str
    title: str
    section: str
    text: str
    vector: List[float] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "title": self.title,
            "section": self.section,
            "text": self.text,
        }


def split_document(doc_id: str, title: str, text: str, max_chars: int = 260) -> List[Chunk]:
    """先按小节切，再对过长的小节滑窗切分。

    内置语料用 ``##`` 分节，一级标题只是文档标题与说明，不进索引；但真实制度文档
    常写成「一级标题 + 正文」。此时把一级标题当作条款本身，避免整篇被跳过、
    外部知识库静默变空。
    """
    chunks: List[Chunk] = []
    # 用「零宽前瞻」在一到三级标题前切段，标题本身保留在片段里。
    sections = re.split(r"(?=^#{1,3}\s)", text.strip(), flags=re.M)
    # 兼容两种真实语料：有 ## / ### 小节时，文档级 # 标题只是说明、跳过；
    # 只有 # 标题 + 正文时，必须把一级标题当条款，否则整篇会被跳过，
    # 外部知识库会静默变成 0 个切片（这个坑曾专门修过并加了告警）。
    has_subsections = any(re.match(r"^#{2,3}\s", line) for line in text.splitlines())
    index = 0
    for raw_section in sections:
        block = raw_section.strip()
        if not block:
            continue
        lines = block.splitlines()
        if lines[0].startswith("# ") and has_subsections:
            # 有明确小节结构时，文档级一级标题与介绍段不是条款，不进索引
            continue
        section = lines[0].lstrip("#").strip() if lines[0].startswith("#") else title
        body = "\n".join(lines[1:]).strip() if lines[0].startswith("#") else block
        if not body:
            continue
        start = 0
        while start < len(body):
            piece = body[start:start + max_chars]
            if len(piece) < 20 and chunks:
                break
            index += 1
            chunks.append(Chunk(
                chunk_id="%s#%02d" % (doc_id, index),
                doc_id=doc_id,
                title=title,
                section=section,
                text=piece,
            ))
            start += max_chars
    return chunks


class VectorStore:
    """内存向量库：文档切片建索引，查询时按余弦相似度取 top-k。"""

    def __init__(self, embedder: Any) -> None:
        self.embedder = embedder
        self.chunks: List[Chunk] = []

    def build_from_dir(self, doc_dir: Optional[Path] = None) -> int:
        doc_dir = Path(doc_dir) if doc_dir else default_doc_dir()
        self.chunks = []
        files = sorted(doc_dir.glob("*.md"))
        for path in files:
            title = path.stem.replace("_", " ")
            for chunk in split_document(path.stem, title, path.read_text(encoding="utf-8")):
                # 条款标题重复两次，提高标题词在检索中的权重
                chunk.vector = self.embedder.embed((chunk.section + " ") * 2 + chunk.text)
                self.chunks.append(chunk)
        if not self.chunks:
            # 配错 INVOICE_DOC_DIR 或文档格式不兼容时，不能让知识库静默变空
            print(
                "[invoice_audit] 警告：语料目录 %s 未建立任何索引片段（.md 文件 %d 个），"
                "请检查目录与文档正文。" % (doc_dir, len(files)),
                file=sys.stderr,
            )
        return len(self.chunks)

    def search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """把问题向量化，与全部切片算余弦相似度，返回得分最高的 top_k 条。

        得分相同的按 chunk_id 排序，保证结果稳定；score<=0 的直接丢弃。
        返回项里带着 chunk_id / doc_id / title / section / text，
        所以答案能逐条回溯到原文 —— 这是「引用溯源」的基础。
        索引只在内存里，没有持久化、没有 rerank、没有混合检索。
        """
        query_vector = self.embedder.embed(query)
        scored = [(cosine(query_vector, chunk.vector), chunk) for chunk in self.chunks]
        scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
        return [
            dict(score=round(score, 4), **chunk.to_dict())
            for score, chunk in scored[:top_k] if score > 0
        ]


_ANSWER_PROMPT = """你是企业制度助手。只依据下面提供的资料回答问题，不要编造。
回答要用中文、简短，并在句末标注引用了哪些条款编号。

参考资料：
"""


def chat_completion(prompt: str, timeout: int = 20) -> str:
    """用 OpenAI 兼容接口生成答案；配置缺失或调用失败时抛异常由调用方回退。"""
    api_key = os.getenv("INVOICE_LLM_API_KEY", "")
    if not api_key:
        raise EmbeddingUnavailable("未配置 INVOICE_LLM_API_KEY")
    base_url = os.getenv("INVOICE_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("INVOICE_LLM_MODEL", "gpt-4o-mini")
    body = {
        "model": model,
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
    }
    request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = json.loads(response.read().decode("utf-8"))
        return str(raw["choices"][0]["message"]["content"]).strip()
    except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise EmbeddingUnavailable("生成失败: %s" % exc) from exc


class RAGEngine:
    """对外提供检索与问答，审核节点与问答接口共用同一份索引。"""

    def __init__(self, doc_dir: Optional[Path] = None, use_llm: bool = False) -> None:
        self.doc_dir = Path(doc_dir) if doc_dir else default_doc_dir()
        # 只在「启用 AI 模式 + 具备向量服务条件」时才用远程语义向量。
        # 建索引期间任何一次 embed 失败，就整体换回 LocalEmbedder
        # 重新建一遍，并把 fallback 置 True（mode 显示 local-fallback），
        # 保证知识库不会因为模型服务抖动而变成空索引。
        self.embedder: Any = (
            RemoteEmbedder() if (use_llm and remote_embedding_enabled()) else LocalEmbedder()
        )
        self.store = VectorStore(self.embedder)
        self.fallback = False
        try:
            self.store.build_from_dir(self.doc_dir)
        except EmbeddingUnavailable:
            self.embedder = LocalEmbedder()
            self.store = VectorStore(self.embedder)
            self.store.build_from_dir(self.doc_dir)
            self.fallback = True

    @property
    def mode(self) -> str:
        if self.fallback:
            return "local-fallback"
        return self.embedder.name

    def chunk_count(self) -> int:
        return len(self.store.chunks)

    def retrieve(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        return self.store.search(query, top_k)

    def answer(self, question: str, use_llm: bool = False) -> Dict[str, Any]:
        """RAG 问答：先检索 Top-3，再决定「生成」还是「摘原文」。

        返回体固定含 answer / sources / mode / embedder：
          no-hit               检索不到片段，明确建议转人工，不编造
          llm                  把片段拼进提示词，让模型只依据资料作答
          extractive           没启用模型，直接列出命中原文
          extractive-fallback  模型生成失败，回退抽取式并带失败原因
        无论哪种模式都返回 sources 原文片段（带 chunk_id 与 score），
        页面可以把答案与依据逐条对照，避免「模型说了算」。
        """
        hits = self.retrieve(question, 3)
        if not hits:
            return {
                "answer": "知识库中没有检索到相关条款，建议转人工确认。",
                "sources": [], "mode": "no-hit", "embedder": self.mode,
            }
        context = "\n\n".join(
            "[%s] %s · %s\n%s" % (item["chunk_id"], item["title"], item["section"], item["text"])
            for item in hits
        )
        if use_llm:
            try:
                answer = chat_completion(_ANSWER_PROMPT + context + "\n\n问题：" + question)
                return {"answer": answer, "sources": hits, "mode": "llm", "embedder": self.mode}
            except EmbeddingUnavailable as exc:
                return {
                    "answer": self._extractive(hits),
                    "sources": hits, "mode": "extractive-fallback",
                    "embedder": self.mode, "note": str(exc),
                }
        return {
            "answer": self._extractive(hits),
            "sources": hits, "mode": "extractive", "embedder": self.mode,
        }

    @staticmethod
    def _extractive(hits: List[Dict[str, Any]]) -> str:
        lines = ["检索到以下相关条款（按相关度排序）："]
        for index, item in enumerate(hits, 1):
            text = item["text"].replace("\n", " ").strip()
            if len(text) > 110:
                text = text[:110] + "…"
            lines.append("%d. [%s] %s（相关度 %.3f）：%s" % (
                index, item["chunk_id"], item["section"], item["score"], text,
            ))
        return "\n".join(lines)
