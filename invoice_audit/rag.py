"""检索增强层（RAG）：制度文档 → 切片 → 向量 → 检索 → 带引用的答案。

【两种后端，同一套对外接口】
    local（默认）   零依赖手写实现：split_document + LocalEmbedder/RemoteEmbedder
                    + VectorStore 手写余弦检索。见下方各节说明。
    langgraph       可选后端，需 ``pip install -e ".[langgraph]"``，
                    用 LangChain 的 MarkdownHeaderTextSplitter +
                    RecursiveCharacterTextSplitter 切片、InMemoryVectorStore
                    建索引、Retriever 检索、LCEL 链生成答案，
                    并用 LangGraph 的 StateGraph 编排「检索 → 命中判定 → 生成」。
                    通过 INVOICE_RAG_BACKEND=langgraph 或 RAGEngine(backend=...)
                    启用；未安装依赖时本文件仍能正常导入，行为与原来完全一致。
    两种后端都返回同样的 answer/sources/mode/embedder 结构，
    所以 webapp.py、workflow.py、前端一行都不用改。
    LangGraph 版把项目自己的 OpenAI 兼容 HTTP 客户端包成 LangChain 的
    Embeddings / Runnable，是为了保留「对话端点与向量端点分开配置」和
    无密钥离线降级这两条已验证的能力。

【一条完整的数据流（local 后端）】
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
from typing import Any, Dict, List, Optional, TypedDict

# ── 可选依赖探测 ──────────────────────────────────────────────────────
# 这些包只在 langgraph 后端用到。缺包时不能让整个模块 import 失败，
# 否则零依赖版（三端联调、离线 CLI、65 项测试）会一起崩掉。
try:
    from langchain_core.documents import Document
    from langchain_core.embeddings import Embeddings
    from langchain_core.output_parsers import StrOutputParser
    from langchain_core.prompts import PromptTemplate
    from langchain_core.runnables import RunnableLambda
    from langchain_core.vectorstores import InMemoryVectorStore
    from langchain_text_splitters import (
        MarkdownHeaderTextSplitter,
        RecursiveCharacterTextSplitter,
    )
    from langgraph.graph import END, START, StateGraph

    LANGGRAPH_AVAILABLE = True
except ImportError:  # pragma: no cover - 取决于是否安装可选依赖
    LANGGRAPH_AVAILABLE = False
    # 类定义时会被求值，给一个占位基类；缺包时 LangGraph 后端本身会被拒绝启用。
    Embeddings = object  # type: ignore[misc,assignment]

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


# ── LangGraph 后端：LangChain 组件 + StateGraph 编排 ────────────────────
# 设计取舍：
#   * 不引入 langchain-openai / openai SDK。模型调用层继续用本文件的
#     chat_completion()（标准库 urllib），因为它实测过「本机对话代理 +
#     百炼 embedding」这种双端点配置，且失败会抛 EmbeddingUnavailable
#     供上层降级。LangChain 侧只负责切片、向量库、Retriever、Prompt 与解析。
#   * 新类都保持 VectorStore 的 build_from_dir()/search()/chunks 形状，
#     RAGEngine 只换 self.store，webapp.py / workflow.py / 前端完全无感。

_HEADERS_TO_SPLIT_ON = [("#", "h1"), ("##", "h2"), ("###", "h3")]


class CompatEmbeddings(Embeddings):
    """把项目自己的 embedder 适配成 LangChain 的 Embeddings 接口。

    LangChain 的 VectorStore 只认 embed_documents(list[str]) 与
    embed_query(str)。这里做一层转发，好处是：
      1. RemoteEmbedder 的 OpenAI 兼容请求、独立 INVOICE_EMBEDDING_* 配置
         和失败语义全部复用，不用再维护一份 SDK 配置；
      2. 没配密钥时把 LocalEmbedder 包进来，LangGraph 版索引照样能建，
         离线演示不会变成空知识库；
      3. embedding 失败仍抛 EmbeddingUnavailable，RAGEngine 的降级循环有效。
    """

    def __init__(self, embedder: Any) -> None:
        self.inner = embedder
        # mode 仍取底层名字（local-hash / openai-embeddings），保证 /api/health
        # 和 README 里「怎么判断是不是真语义向量」的口径不变。
        self.name = getattr(embedder, "name", "unknown")

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        """建索引时批量向量化；失败不吞异常，交给上层整体降级。"""
        return [self.inner.embed(text) for text in texts]

    def embed_query(self, text: str) -> List[float]:
        """检索时把问题向量化，必须与文档用同一个 embedder。"""
        return self.inner.embed(text)


def split_document_langchain(
    doc_id: str,
    title: str,
    text: str,
    chunk_size: int = 260,
    chunk_overlap: int = 40,
) -> List[Any]:
    """用 LangChain 的 Markdown 分节 + 递归字符切分替代手写 split_document()。

    返回 LangChain Document，metadata 里保留本项目的溯源字段
    （chunk_id / doc_id / title / section / text），因此 sources 契约不变。
    page_content 用「小节标题重复两次 + 正文」参与向量化，沿用原实现里
    提高标题权重的技巧；metadata["text"] 才是给页面看的原文。

    两个必须保留的边界处理：
      * 只有一级标题或纯文本的外部制度文档，整篇当一个条款切，
        否则 MarkdownHeaderTextSplitter 会切出 0 片（这个坑以前修过）；
      * 存在 ##/### 时，文档级 # 标题下的介绍段不进索引，避免标题噪声。
    """
    has_subsections = any(re.match(r"^#{2,3}\s", line) for line in text.splitlines())
    if has_subsections:
        header_docs = MarkdownHeaderTextSplitter(
            headers_to_split_on=_HEADERS_TO_SPLIT_ON,
            strip_headers=True,  # 标题进 metadata，不重复出现在正文里
        ).split_text(text)
    else:
        header_docs = [Document(page_content=text.strip(), metadata={})]

    # 中文语料按段落 → 换行 → 句号/分号递归切，超长才按字符切；
    # chunk_overlap 让跨片段的条款不至于被拦腰截断。
    sub_splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", "。", "；", " ", ""],
    )

    documents: List[Any] = []
    index = 0
    for header_doc in header_docs:
        metadata = dict(header_doc.metadata or {})
        if has_subsections and not (metadata.get("h2") or metadata.get("h3")):
            continue
        # 取最深一级标题作为 section，贴近原实现只显示条款名的效果
        section = (
            metadata.get("h3") or metadata.get("h2")
            or metadata.get("h1") or title
        )
        for piece in sub_splitter.split_text(header_doc.page_content):
            piece = piece.strip()
            if not piece:
                continue
            index += 1
            documents.append(Document(
                page_content=(str(section) + " ") * 2 + piece,
                metadata={
                    "chunk_id": "%s#%02d" % (doc_id, index),
                    "doc_id": doc_id,
                    "title": title,
                    "section": str(section),
                    "text": piece,
                },
            ))
    return documents


class LangChainVectorStore:
    """langchain_core 的 InMemoryVectorStore 包装，替换手写余弦检索。

    对外形状与 VectorStore 一致：build_from_dir() 返回切片数、
    search() 返回带 score 的 sources、.chunks 供 chunk_count() 取长度。
    self.retriever 是框架原生 Retriever，后面 workflow.py 改 LangGraph 时
    可以直接把检索挂成主图里的一个节点。
    """

    def __init__(self, embedder: Any) -> None:
        self.embedder = embedder
        self.store: Any = None
        self.retriever: Any = None
        self.chunks: List[Any] = []

    def build_from_dir(self, doc_dir: Optional[Path] = None) -> int:
        doc_dir = Path(doc_dir) if doc_dir else default_doc_dir()
        documents: List[Any] = []
        files = sorted(doc_dir.glob("*.md"))
        for path in files:
            title = path.stem.replace("_", " ")
            documents.extend(split_document_langchain(
                path.stem, title, path.read_text(encoding="utf-8")
            ))
        self.store = InMemoryVectorStore(self.embedder)
        if documents:
            # add_documents 内部批量调 embed_documents()；远程挂了会抛
            # EmbeddingUnavailable，由 RAGEngine 换 LocalEmbedder 整体重建。
            self.store.add_documents(documents)
        self.retriever = self.store.as_retriever(search_kwargs={"k": 3})
        self.chunks = documents
        if not self.chunks:
            print(
                "[invoice_audit] 警告：LangGraph 后端在 %s 未建立任何索引片段"
                "（.md 文件 %d 个），请检查 INVOICE_DOC_DIR 与文档正文。"
                % (doc_dir, len(files)),
                file=sys.stderr,
            )
        return len(self.chunks)

    def search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """用 similarity_search_with_score 而非 retriever，因为前端要显示 score。

        框架已按相似度降序排好；这里把 metadata 摊平成原来 sources 的字段，
        于是 answer() / 工作流 / 页面拿到的 dict 与 local 后端逐字段一致。
        """
        if self.store is None:
            return []
        pairs = self.store.similarity_search_with_score(query, k=top_k)
        keys = ("chunk_id", "doc_id", "title", "section", "text")
        return [
            dict(score=round(float(score), 4), **{key: doc.metadata[key] for key in keys})
            for doc, score in pairs if score > 0
        ]


def build_answer_chain() -> Any:
    """LCEL 链：PromptTemplate → 模型调用 → StrOutputParser。

    模型调用这一环用 RunnableLambda 包住 chat_completion()，而不是
    ChatOpenAI：本项目的对话端点是可通过 INVOICE_LLM_BASE_URL 指向的
    OpenAI 兼容代理，复用自写客户端最稳。要换官方实现时，只需把
    RunnableLambda 换成 ChatOpenAI 并加 langchain-openai 依赖。
    """
    prompt = PromptTemplate.from_template(
        _ANSWER_PROMPT + "{context}\n\n问题：{question}"
    )
    invoke_model = RunnableLambda(lambda value: chat_completion(value.to_string()))
    return prompt | invoke_model | StrOutputParser()


class RAGState(TypedDict, total=False):
    """LangGraph 状态：节点间只传递这几个字段，便于打断点看每一步。"""

    question: str
    use_llm: bool
    hits: List[Dict[str, Any]]
    answer: str
    sources: List[Dict[str, Any]]
    mode: str
    embedder: str
    note: str


def build_rag_graph(engine: Any) -> Any:
    """把 RAG 编成 LangGraph 状态图，返回编译后的 Runnable。

        START → retrieve ─┬─ 有命中 → generate → END
                          └─ 无命中 → no_hit  → END

    编译后的子图本身是 Runnable，workflow.py 改 LangGraph 时可以直接
    .invoke({"question": ...}) 或挂成一个节点，不用重写检索逻辑。
    """
    chain = build_answer_chain()

    def retrieve_node(state: RAGState) -> Dict[str, Any]:
        return {"hits": engine.retrieve(state["question"], 3)}

    def route_after_retrieve(state: RAGState) -> str:
        # 条件边是 LangGraph 相对「写死 if/else」最直观的价值：
        # 没命中就短路到 no_hit，绝不把空 context 交给模型编答案。
        return "generate" if state.get("hits") else "no_hit"

    def generate_node(state: RAGState) -> Dict[str, Any]:
        hits = state["hits"]
        context = "\n\n".join(
            "[%s] %s · %s\n%s" % (
                item["chunk_id"], item["title"], item["section"], item["text"],
            )
            for item in hits
        )
        base = {"sources": hits, "embedder": engine.mode}
        if not state.get("use_llm"):
            return dict(base, answer=engine._extractive(hits), mode="extractive")
        try:
            answer = chain.invoke({"context": context, "question": state["question"]})
            return dict(base, answer=answer, mode="llm")
        except Exception as exc:  # LangChain 会把 RunnableLambda 的异常包一层
            # 生成失败一律降级为抽取式并留痕，与原 answer() 的
            # extractive-fallback 语义保持一致。
            return dict(
                base,
                answer=engine._extractive(hits),
                mode="extractive-fallback",
                note="模型生成失败: %s" % exc,
            )

    def no_hit_node(state: RAGState) -> Dict[str, Any]:
        return {
            "answer": "知识库中没有检索到相关条款，建议转人工确认。",
            "sources": [], "mode": "no-hit", "embedder": engine.mode,
        }

    builder = StateGraph(RAGState)
    builder.add_node("retrieve", retrieve_node)
    builder.add_node("generate", generate_node)
    builder.add_node("no_hit", no_hit_node)
    builder.add_edge(START, "retrieve")
    builder.add_conditional_edges(
        "retrieve",
        route_after_retrieve,
        {"generate": "generate", "no_hit": "no_hit"},
    )
    builder.add_edge("generate", END)
    builder.add_edge("no_hit", END)
    return builder.compile()


class RAGEngine:
    """对外提供检索与问答，审核节点与问答接口共用同一份索引。

    backend="local"     默认，零依赖手写实现（原有行为与测试基线）；
    backend="langgraph" 走 LangChain 组件 + LangGraph 状态图。
    也可用环境变量 INVOICE_RAG_BACKEND 全局切换。
    """

    def __init__(
        self,
        doc_dir: Optional[Path] = None,
        use_llm: bool = False,
        backend: Optional[str] = None,
    ) -> None:
        self.doc_dir = Path(doc_dir) if doc_dir else default_doc_dir()
        # 后端选择：显式参数 > 环境变量 > 默认 local（保持零依赖基线）。
        self.backend = (
            backend or os.getenv("INVOICE_RAG_BACKEND", "local")
        ).strip().lower()
        if self.backend not in ("local", "langgraph"):
            raise ValueError(
                "INVOICE_RAG_BACKEND 只支持 local / langgraph，收到 %r" % self.backend
            )
        if self.backend == "langgraph" and not LANGGRAPH_AVAILABLE:
            raise RuntimeError(
                'LangGraph 后端需要可选依赖：pip install -e ".[langgraph]"'
            )
        # 只在「启用 AI 模式 + 具备向量服务条件」时才用远程语义向量。
        self.embedder: Any = (
            RemoteEmbedder() if (use_llm and remote_embedding_enabled()) else LocalEmbedder()
        )
        self.fallback = False
        self.graph: Any = None
        # 建索引最多两轮：任一切片 embed 失败就整体换 LocalEmbedder 重建，
        # 并把 fallback 置 True（mode 显示 local-fallback），保证知识库不会
        # 因为模型服务抖动而静默变空。两种后端都遵守这个约定。
        for attempt in range(2):
            self.store: Any = (
                LangChainVectorStore(CompatEmbeddings(self.embedder))
                if self.backend == "langgraph" else VectorStore(self.embedder)
            )
            try:
                self.store.build_from_dir(self.doc_dir)
                break
            except EmbeddingUnavailable:
                if attempt or isinstance(self.embedder, LocalEmbedder):
                    raise
                self.embedder = LocalEmbedder()
                self.fallback = True
        if self.backend == "langgraph":
            self.graph = build_rag_graph(self)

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

        langgraph 后端改由 StateGraph 走同样的四个分支：
        retrieve →（有命中？）generate / no_hit，节点里再决定
        llm / extractive / extractive-fallback。返回体字段完全一致，
        所以 /api/rag/ask 的契约不变。
        """
        if self.backend == "langgraph":
            state = self.graph.invoke({"question": question, "use_llm": use_llm})
            keys = ("answer", "sources", "mode", "embedder", "note")
            return {key: state[key] for key in keys if key in state}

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
