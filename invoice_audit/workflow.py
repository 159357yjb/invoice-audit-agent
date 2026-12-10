"""可配置工作流编排：把固定流水线铺开成可执行、可暂停、可追溯的节点链。

【两种编排后端，同一套节点实现】
    local      默认，本文件的 _execute() 按 JSON 的 next / branches 顺序执行。
    langgraph  设置 INVOICE_WORKFLOW_BACKEND=langgraph 后启用，由 LangGraph
               StateGraph 负责节点、条件边和人工中断；节点仍调用本文件同一组
               _h_xxx()，所以规则、RAG 和回写行为不会出现第二套实现。
    LangGraph 版额外返回 checkpoint 信息，可验证流程确实由 Checkpointer
    持久化。人工复核仍通过 /api/workflow/resume 恢复。没装可选依赖时，
    服务会在启动阶段明确报错，不会静默假装已走 LangGraph。

【和 agent.py 的区别】
    agent.py 是一次性跑完的 4 步流水线（抽取→规则→制度→结论）。
    本文件把同样的能力拆成 8 种节点，由 data/workflows/*.json 决定
    「先做什么、后做什么、什么情况下暂停、最后回写到哪」，
    并在每个节点记录耗时、摘要和 detail，形成前端能画的 trace。
    两者复用同一个 AuditAgent / RAGEngine，因此对同一张票结论一致。

【流程定义长什么样】
    JSON 里有 id / name / version / entry（入口节点）/ nodes（节点字典）。
    每个节点有 type 和 label，多数还有 next（下一个节点）；
    condition 节点额外带 branches，把 verdict 映射到不同分支。
    仓库自带两份：expense-review（含人工复核，会暂停）、
    quick-review（无暂停，适合业务系统同步调用）。

【8 种节点类型 = self.handlers 分派表】
    extract       调抽取器，payload → Invoice
    rules         跑 8 条规则，结果存进 context
    decide        按 block / warn 算 verdict，并组装 AuditReport
    rag           用「费用类别 + 未通过项 + 制度标题」检索知识库
    explain       生成 ≤120 字审核说明（llm / template / llm-fallback）
    condition     按 verdict 选分支（对应 BPMN 排他网关）
    human_review  暂停流程，等 approve / reject（对应人工任务）
    callback      把结论回写业务系统，并结束流程
    注意：这是**代码写死的节点分派表**，不是模型自主选择工具；
    模型不知道有哪些节点，也不决定下一步，路径完全由 JSON 定义。

【暂停与恢复怎么做】
    _execute() 顺序执行；节点返回 pause=True 时把 status 置 paused，
    记下 current_node 和 resume_token 并直接 return。
    resume() 校验状态和 decision，把人工意见追加进 trace、改写 verdict
    与报告摘要，再从该节点的 next 继续跑。
    runs 只是个内存字典：流程实例、暂停状态、回执重启全丢。

【回写的两种实现】
    InMemoryBusinessSink  默认，回执存在内存 records 列表，供演示/测试。
    HTTPBusinessSink      配了 INVOICE_BUSINESS_CALLBACK_URL 时把结论
                          POST 给业务系统，失败只记 failed，不阻断流程。
    接真实系统时建议关掉 Python 侧回写，由 Java 统一落库，避免双写。

【判定权与降级】
    verdict 仍由 rules 结果算出，LLM 只用于抽取和写说明；
    explain_mode 会明确记录 llm / template / llm-fallback，
    模型失败时回退到模板说明，不假装成功。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib import request as urllib_request

from .agent import AuditAgent
from .extractor import ExtractorUnavailable, RegexExtractor
from .models import AuditReport, Verdict
from .rag import EmbeddingUnavailable, RAGEngine, chat_completion

try:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt

    LANGGRAPH_WORKFLOW_AVAILABLE = True
except ImportError:  # pragma: no cover - 取决于可选依赖是否安装
    LANGGRAPH_WORKFLOW_AVAILABLE = False

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = ROOT / "data" / "workflows"

_EXPLAIN_PROMPT = """你是财务审核助手。根据下面的规则检查结果与制度检索片段，
用中文写一段不超过 120 字的审核说明，说明结论与主要依据，不要编造未提供的信息。

检查结果与依据：
"""

_CATEGORY_WORDS = {
    "meal": "餐饮", "lodging": "住宿", "travel": "差旅交通",
    "office": "办公用品", "transport": "交通",
}


class WorkflowError(Exception):
    """流程定义或恢复状态不合法。"""


class BusinessSink:
    """业务系统回写接口。换成真实系统时实现这一个方法即可。"""

    name = "base"

    def write_back(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError


class InMemoryBusinessSink(BusinessSink):
    """模拟业务系统：把回写结果存在内存里，供演示与测试。"""

    name = "mock-business"

    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def write_back(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        record = {
            "receipt": "RCP-%04d" % (len(self.records) + 1),
            "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **payload,
        }
        self.records.append(record)
        return {"receipt": record["receipt"], "status": "accepted", "target": self.name}


class HTTPBusinessSink(BusinessSink):
    """真实系统回写：配置回调地址后把结论 POST 过去，失败不阻断流程。"""

    name = "http-business"

    def __init__(self, url: str, timeout: int = 5) -> None:
        self.url = url
        self.timeout = timeout

    def write_back(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        req = urllib_request.Request(
            self.url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib_request.urlopen(req, timeout=self.timeout) as response:
                body = response.read().decode("utf-8")[:500]
            return {"status": "delivered", "http_status": response.status, "response": body, "target": self.url}
        except OSError as exc:
            return {"status": "failed", "error": str(exc), "target": self.url}


def build_business_sink() -> BusinessSink:
    url = os.getenv("INVOICE_BUSINESS_CALLBACK_URL", "").strip()
    return HTTPBusinessSink(url) if url else InMemoryBusinessSink()


@dataclass
class Trace:
    node: str
    type: str
    label: str
    status: str
    duration_ms: int
    summary: str
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node": self.node, "type": self.type, "label": self.label,
            "status": self.status, "duration_ms": self.duration_ms,
            "summary": self.summary, "detail": self.detail,
        }


@dataclass
class RunState:
    """一次流程实例的运行态，也是各节点之间共享的「黑板」。

    context 保存节点间传递的中间产物：payload / invoice / invoice_dict /
    checks / verdict / policy_refs / rag_hits / explanation / report / receipt。
    trace 是逐节点执行日志（节点、耗时、摘要、detail）；
    status 取 running / paused / completed；current_node + resume_token
    记录「暂停在哪、用什么恢复」。to_dict() 决定前端能看到的字段。

    注意：整个对象只存在 WorkflowEngine.runs 这个内存字典里，
    服务重启后流程实例、暂停状态和回执都会丢失，生产要外置存储。
    """

    run_id: str
    workflow_id: str
    context: Dict[str, Any] = field(default_factory=dict)
    trace: List[Trace] = field(default_factory=list)
    status: str = "running"
    verdict: str = ""
    current_node: str = ""
    resume_token: str = ""

    def to_dict(self) -> Dict[str, Any]:
        context = self.context
        result = {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "status": self.status,
            "verdict": self.verdict,
            "current_node": self.current_node,
            "resume_token": self.resume_token,
            "engine": "local",
            "checkpoint": None,
            "trace": [item.to_dict() for item in self.trace],
            "explanation": context.get("explanation", ""),
            "explain_mode": context.get("explain_mode", ""),
            "rag_hits": context.get("rag_hits", []),
            "report": context.get("report"),
            "receipt": context.get("receipt"),
        }
        result.update(context.get("runtime", {}))
        return result


def load_definitions(directory: Path = WORKFLOW_DIR) -> Dict[str, Dict[str, Any]]:
    definitions = {}
    for path in sorted(directory.glob("*.json")):
        definition = json.loads(path.read_text(encoding="utf-8"))
        definitions[definition["id"]] = definition
    return definitions


def list_definitions(directory: Path = WORKFLOW_DIR) -> List[Dict[str, Any]]:
    return [
        {"id": item["id"], "name": item["name"], "version": item.get("version", ""),
         "nodes": len(item["nodes"]), "entry": item["entry"]}
        for item in load_definitions(directory).values()
    ]


class WorkflowEngine:
    """按 JSON 定义逐节点执行，记录轨迹，并在人工复核节点暂停。"""

    engine_name = "local"

    def __init__(
        self,
        definition: Dict[str, Any],
        agent: Optional[AuditAgent] = None,
        rag: Optional[RAGEngine] = None,
        sink: Optional[BusinessSink] = None,
        use_llm: bool = False,
        backend: Optional[str] = None,
        lazy: bool = False,
    ) -> None:
        self.definition = definition
        self.use_llm = use_llm
        self.backend = (
            backend or os.getenv("INVOICE_WORKFLOW_BACKEND", "local")
        ).strip().lower()
        if self.backend not in ("local", "langgraph"):
            raise WorkflowError(
                "INVOICE_WORKFLOW_BACKEND 只支持 local / langgraph，收到 %r" % self.backend
            )
        if self.backend == "langgraph" and not LANGGRAPH_WORKFLOW_AVAILABLE:
            raise WorkflowError(
                'LangGraph 工作流后端需要可选依赖：pip install -e ".[langgraph]"'
            )
        self.agent = agent
        self.rag = rag
        if not lazy:
            self._ensure_capabilities()
        self.sink = sink or build_business_sink()
        # 流程实例只放内存：重启后 runs 清空，暂停中的人工复核也会丢失。
        self.runs: Dict[str, RunState] = {}
        # 节点类型 → Python 函数的分派表。注意这是**代码写死的映射**，
        # 不是「工具注册表」：模型不知道有哪些节点，也不会选择调用哪个，
        # 走哪条路由完全由 JSON 里的 next / branches 决定。
        # 想加节点类型，在这里注册一个 _h_xxx 处理函数即可。
        self.handlers: Dict[str, Callable[[RunState, Dict[str, Any], str], Dict[str, Any]]] = {
            "extract": self._h_extract,
            "rules": self._h_rules,
            "decide": self._h_decide,
            "rag": self._h_rag,
            "explain": self._h_explain,
            "condition": self._h_condition,
            "human_review": self._h_human,
            "callback": self._h_callback,
        }
        self._compiled_graph: Any = None
        self.engine_name = self.backend

    def _ensure_capabilities(self) -> None:
        """只在流程真正执行时创建抽取器与 RAG 索引。"""
        if self.agent is None:
            self.agent = AuditAgent(use_llm=self.use_llm)
        if self.rag is None:
            self.rag = RAGEngine(use_llm=self.use_llm)

    def run(self, payload: Dict[str, Any]) -> RunState:
        self._ensure_capabilities()
        state = RunState(
            run_id=uuid.uuid4().hex[:12],
            workflow_id=self.definition["id"],
            context={"payload": payload, "runtime": {"engine": self.backend}},
        )
        self.runs[state.run_id] = state
        if self.backend == "langgraph":
            return self._run_langgraph(state)
        self._execute(state, self.definition["entry"])
        return state

    def resume(self, run_id: str, decision: str, note: str = "") -> RunState:
        """人工复核后恢复暂停的流程。

        要求实例存在且 status == paused，decision 只能是 approve / reject。
        先把审批意见追加进 trace，再改写 verdict 与报告摘要
        （reject → reject，approve → pass），清空暂停标记，
        最后从人工节点的 next 继续 _execute()。
        注意：人工审批可以改结论，但这是**人**的决定，不是模型自主改判。
        """
        state = self.runs.get(run_id)
        if not state or state.status != "paused":
            raise WorkflowError("流程不存在或不在等待复核状态")
        if decision not in ("approve", "reject"):
            raise WorkflowError("decision 只能是 approve 或 reject")
        if self.backend == "langgraph":
            return self._resume_langgraph(state, decision, note)
        state.trace.append(Trace(
            node=state.current_node, type="human_review", label="人工复核",
            status="resumed", duration_ms=0,
            summary="审批意见：%s%s" % (decision, " · " + note if note else ""),
            detail={"decision": decision, "note": note},
        ))
        if decision == "reject":
            state.verdict = "reject"
            state.context["verdict"] = "reject"
        else:
            state.verdict = "pass"
            state.context["verdict"] = "pass"
        report = state.context.get("report")
        if isinstance(report, dict):
            report["verdict"] = state.verdict
            report["summary"] = "人工复核后结论：%s。%s" % (
                "通过" if decision == "approve" else "拒绝报销", report.get("summary", ""),
            )
        node = self.definition["nodes"][state.current_node]
        state.current_node = ""
        state.resume_token = ""
        state.status = "running"
        self._execute(state, node.get("next"))
        return state

    def get(self, run_id: str) -> Optional[RunState]:
        return self.runs.get(run_id)

    def _execute(self, state: RunState, node_id: str) -> None:
        """按 next 指针顺序执行节点，直到结束、暂停或没有下一个节点。

        每步：查节点定义 → 从 handlers 分派表找处理函数 → 计时执行 →
        往 trace 追加一条记录。处理函数用返回字典控制流程：
            pause=True → 状态置 paused、记下 current_node，等 resume()
            stop=True  → 状态置 completed，通常是回写节点
            next       → 覆盖 JSON 里写的默认 next（条件分支就是这么实现的）
            summary / detail → 写进 trace，前端据此画流程轨迹
        20 步上限是防呆：JSON 写错形成环时直接报错，不会死循环。
        """
        nodes = self.definition["nodes"]
        steps = 0
        while node_id:
            steps += 1
            if steps > 20:
                raise WorkflowError("节点执行超过 20 步，可能存在循环")
            node = nodes.get(node_id)
            if not node:
                raise WorkflowError("未定义的节点：%s" % node_id)
            handler = self.handlers.get(node["type"])
            if not handler:
                raise WorkflowError("未实现的节点类型：%s" % node["type"])
            started = time.perf_counter()
            result = handler(state, node, "")
            elapsed = int(round((time.perf_counter() - started) * 1000))
            state.trace.append(Trace(
                node=node_id, type=node["type"], label=node.get("label", node_id),
                status="paused" if result.get("pause") else "done",
                duration_ms=elapsed, summary=result.get("summary", ""),
                detail=result.get("detail", {}),
            ))
            if result.get("pause"):
                state.status = "paused"
                state.current_node = node_id
                state.resume_token = uuid.uuid4().hex[:12]
                return
            if result.get("stop"):
                state.status = "completed"
                return
            node_id = result.get("next") or node.get("next") or ""
        state.status = "completed"

    def _build_langgraph(self) -> Any:
        """把 JSON 流程编译成 LangGraph，节点仍委托给 _h_xxx()。

        JSON 是业务流程图，LangGraph 是运行时。两者职责分开后，流程定义
        仍然可以直接阅读和修改；LangGraph 只负责条件边、检查点和中断恢复。
        """
        builder = StateGraph(dict)

        for node_id, node in self.definition["nodes"].items():
            builder.add_node(node_id, self._lg_node(node_id, node))

        builder.add_edge(START, self.definition["entry"])
        for node_id, node in self.definition["nodes"].items():
            if node["type"] == "condition":
                builder.add_conditional_edges(
                    node_id,
                    self._lg_route(node),
                    self._lg_branch_targets(node),
                )
            elif node.get("next"):
                builder.add_edge(node_id, node["next"])
            else:
                builder.add_edge(node_id, END)

        return builder.compile(checkpointer=InMemorySaver())

    def _lg_node(self, node_id: str, node: Dict[str, Any]) -> Callable[[Dict[str, Any]], Any]:
        def execute(graph_state: Dict[str, Any]) -> Any:
            state: RunState = self.runs[graph_state["run_id"]]
            if node["type"] == "human_review":
                decision = interrupt({
                    "run_id": state.run_id,
                    "node": node_id,
                    "verdict": state.verdict,
                    "question": "等待人工复核：approve / reject",
                })
                return self._lg_resume_human(state, node_id, decision)

            started = time.perf_counter()
            result = self.handlers[node["type"]](state, node, "")
            elapsed = int(round((time.perf_counter() - started) * 1000))
            state.trace.append(Trace(
                node=node_id, type=node["type"], label=node.get("label", node_id),
                status="done", duration_ms=elapsed, summary=result.get("summary", ""),
                detail=result.get("detail", {}),
            ))
            return self._lg_result(state)
        return execute

    @staticmethod
    def _lg_route(node: Dict[str, Any]) -> Callable[[Dict[str, Any]], str]:
        def route(graph_state: Dict[str, Any]) -> str:
            verdict = graph_state.get("verdict", "")
            branches = node.get("branches", {})
            return branches.get(verdict) or branches.get("default") or node.get("next") or END
        return route

    @staticmethod
    def _lg_branch_targets(node: Dict[str, Any]) -> Dict[str, str]:
        branches = dict(node.get("branches", {}))
        # LangGraph 的 path_map 键对应 route 返回值。这里按 verdict
        # 映射到目标节点，不能直接把目标节点名当成键。
        targets: Dict[str, str] = {}
        for verdict, target in branches.items():
            targets[verdict] = target
            targets[target] = target
        if node.get("next"):
            targets[node["next"]] = node["next"]
        targets["default"] = node.get("next", END)
        return targets

    @staticmethod
    def _lg_result(state: RunState) -> Dict[str, Any]:
        return {
            "run_id": state.run_id,
            "verdict": state.verdict,
            "status": state.status,
        }

    def _lg_resume_human(self, state: RunState, node_id: str, decision: Any) -> Dict[str, Any]:
        if isinstance(decision, dict):
            choice = str(decision.get("decision", ""))
            note = str(decision.get("note", "") or "")
        else:
            choice, note = str(decision), ""
        if choice not in ("approve", "reject"):
            raise WorkflowError("decision 只能是 approve 或 reject")
        state.trace.append(Trace(
            node=node_id, type="human_review", label="人工复核",
            status="resumed", duration_ms=0,
            summary="审批意见：%s%s" % (choice, " · " + note if note else ""),
            detail={"decision": choice, "note": note},
        ))
        state.verdict = "reject" if choice == "reject" else "pass"
        state.context["verdict"] = state.verdict
        report = state.context.get("report")
        if isinstance(report, dict):
            report["verdict"] = state.verdict
            report["summary"] = "人工复核后结论：%s。%s" % (
                "通过" if choice == "approve" else "拒绝报销", report.get("summary", ""),
            )
        state.current_node = ""
        state.resume_token = ""
        state.status = "running"
        return self._lg_result(state)

    def _run_langgraph(self, state: RunState) -> RunState:
        graph = self._compiled_graph or self._build_langgraph()
        self._compiled_graph = graph
        config = {"configurable": {"thread_id": state.run_id}}
        graph.invoke({
            "run_id": state.run_id,
            "payload": state.context["payload"],
        }, config)
        snapshot = graph.get_state(config)
        state.context["runtime"]["checkpoint"] = {
            "thread_id": state.run_id,
            "next": list(snapshot.next),
        }
        if snapshot.next:
            state.status = "paused"
            state.current_node = "human"
            state.resume_token = state.run_id
            state.trace.append(Trace(
                node="human", type="human_review", label="人工复核",
                status="paused", duration_ms=0,
                summary="LangGraph 已中断，等待人工复核",
                detail={"resume_with": "approve / reject"},
            ))
        elif not snapshot.next:
            state.status = "completed"
        return state

    def _resume_langgraph(self, state: RunState, decision: str, note: str) -> RunState:
        graph = self._compiled_graph or self._build_langgraph()
        self._compiled_graph = graph
        config = {"configurable": {"thread_id": state.run_id}}
        graph.invoke(Command(resume={"decision": decision, "note": note}), config)
        snapshot = graph.get_state(config)
        state.status = "completed" if not snapshot.next else "running"
        state.context["runtime"]["checkpoint"] = {
            "thread_id": state.run_id,
            "next": list(snapshot.next),
        }
        return state

    def _h_extract(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        self._ensure_capabilities()
        assert self.agent is not None
        payload = state.context["payload"]
        try:
            invoice = self.agent.extractor.extract(payload)
        except ExtractorUnavailable:
            invoice = RegexExtractor().extract(payload)
            invoice.extractor = "regex-fallback"
        state.context["invoice"] = invoice
        state.context["invoice_dict"] = invoice.to_dict()
        return {
            "summary": "抽取方式 %s，发票号 %s" % (invoice.extractor, invoice.number or "缺失"),
            "detail": {"extractor": invoice.extractor, "number": invoice.number},
        }

    def _h_rules(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        self._ensure_capabilities()
        assert self.agent is not None
        invoice = state.context["invoice"]
        checks = self.agent.engine.run(invoice)
        state.context["check_objects"] = checks
        state.context["checks"] = [item.to_dict() for item in checks]
        failed = [item.title for item in checks if not item.passed]
        return {
            "summary": "执行 %d 条规则，%d 项未通过" % (len(checks), len(failed)),
            "detail": {"total": len(checks), "failed": failed},
        }

    def _h_decide(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        self._ensure_capabilities()
        assert self.agent is not None
        checks = state.context["checks"]
        blocked = [item for item in checks if not item["passed"] and item["severity"] == "block"]
        warned = [item for item in checks if not item["passed"] and item["severity"] == "warn"]
        verdict = "reject" if blocked else ("review" if warned else "pass")
        label = {"pass": "通过", "review": "转人工复核", "reject": "拒绝报销"}[verdict]
        summary = "共 %d 项检查，%d 项拦截、%d 项告警，结论：%s。" % (
            len(checks), len(blocked), len(warned), label,
        )
        state.context["verdict"] = verdict
        state.verdict = verdict
        policy_refs = self.agent.policy.retrieve(state.context["invoice"], top_k=2)
        state.context["policy_refs"] = policy_refs
        report = AuditReport(
            invoice=state.context["invoice"],
            checks=state.context["check_objects"],
            policy_refs=policy_refs,
            verdict=Verdict(verdict),
            summary=summary,
        )
        state.context["report"] = report.to_dict()
        return {"summary": "结论判定为 %s" % label.upper(), "detail": {"verdict": verdict}}

    def _h_rag(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        self._ensure_capabilities()
        assert self.rag is not None
        invoice = state.context["invoice_dict"]
        failed = [item["title"] for item in state.context["checks"] if not item["passed"]]
        ref_titles = [ref.get("title", "") for ref in state.context.get("policy_refs", [])]
        category_word = _CATEGORY_WORDS.get(invoice.get("category", ""), invoice.get("category", ""))
        # 风险项重复一次，让检索更聚焦于本次未通过的规则
        parts = [category_word] + failed + failed + ref_titles
        query = " ".join(part for part in parts if part) or "费用报销制度"
        hits = self.rag.retrieve(query, 3)
        state.context["rag_hits"] = hits
        return {
            "summary": "检索到 %d 个相关文档片段（%s）" % (len(hits), self.rag.mode),
            "detail": {"chunks": [hit["chunk_id"] for hit in hits], "embedder": self.rag.mode},
        }

    def _h_explain(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        failed = [item for item in state.context["checks"] if not item["passed"]]
        hits = state.context["rag_hits"]
        parts = ["未通过：" + "、".join(item["title"] for item in failed)] if failed else ["全部检查通过"]
        if hits:
            parts.append("检索依据：" + "、".join(hit["section"] for hit in hits))
        explanation = "；".join(parts)
        # 三级说明生成：默认模板拼接；启用模型则把「结论 + 未通过项 +
        # 检索片段」组成 JSON 交给模型写 ≤120 字；失败退回模板并标
        # llm-fallback。explain_mode 会写进 context，trace 里可查，
        # 绝不把「降级成功」伪装成「模型生成成功」。
        mode = "template"
        if self.use_llm and os.getenv("INVOICE_LLM_API_KEY"):
            material = json.dumps({
                "verdict": state.context["verdict"],
                "failed_checks": [item["title"] for item in failed],
                "rag_chunks": [{"section": hit["section"], "text": hit["text"]} for hit in hits],
            }, ensure_ascii=False)
            try:
                explanation = chat_completion(_EXPLAIN_PROMPT + material)
                mode = "llm"
            except EmbeddingUnavailable:
                mode = "llm-fallback"
        state.context["explanation"] = explanation
        state.context["explain_mode"] = mode
        return {"summary": "审核说明已生成（%s）" % mode, "detail": {"mode": mode}}

    def _h_condition(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        """条件分支：按 verdict 从 branches 里挑下一个节点。

        对应真实系统里 BPMN 的排他网关（pass 放行 / review 转人工 /
        reject 退回）。分支依据是规则算出的确定性字段，
        不是模型临场判断；找不到匹配分支时用 default 或节点自带 next。
        """
        verdict = state.context["verdict"]
        branches = node.get("branches", {})
        target = branches.get(verdict) or branches.get("default") or node.get("next") or ""
        return {
            "next": target,
            "summary": "结论 %s → 进入 %s 分支" % (verdict.upper(), target),
            "detail": {"verdict": verdict, "branch": target},
        }

    def _h_human(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        return {
            "pause": True,
            "summary": "转人工复核，流程已暂停，等待审批意见",
            "detail": {"resume_with": "approve / reject", "next": node.get("next", "")},
        }

    def _h_callback(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
        payload = {
            "run_id": state.run_id,
            "verdict": state.context["verdict"],
            "invoice_number": state.context["invoice_dict"].get("number", ""),
            "explanation": state.context.get("explanation", ""),
            "chunks": [hit["chunk_id"] for hit in state.context["rag_hits"]],
        }
        receipt = self.sink.write_back(payload)
        state.context["receipt"] = receipt
        return {
            "stop": True,
            "summary": "结论已回写业务系统（%s）" % self.sink.name,
            "detail": {"receipt": receipt},
        }
