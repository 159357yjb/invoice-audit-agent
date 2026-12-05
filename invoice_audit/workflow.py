"""可配置工作流编排：把固定流水线换成可执行、可暂停、可追溯的流程定义。

流程用 JSON 描述，节点类型可插拔。真实系统里这一层对应 Activiti 的一个
ServiceTask；条件分支的 pass / review / reject 可直接映射到 BPMN 网关。

判定权仍在确定性规则里，LLM 只用于字段抽取和说明生成。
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
        return {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "status": self.status,
            "verdict": self.verdict,
            "current_node": self.current_node,
            "resume_token": self.resume_token,
            "trace": [item.to_dict() for item in self.trace],
            "explanation": context.get("explanation", ""),
            "explain_mode": context.get("explain_mode", ""),
            "rag_hits": context.get("rag_hits", []),
            "report": context.get("report"),
            "receipt": context.get("receipt"),
        }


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

    def __init__(
        self,
        definition: Dict[str, Any],
        agent: Optional[AuditAgent] = None,
        rag: Optional[RAGEngine] = None,
        sink: Optional[BusinessSink] = None,
        use_llm: bool = False,
    ) -> None:
        self.definition = definition
        self.use_llm = use_llm
        self.agent = agent or AuditAgent(use_llm=use_llm)
        self.rag = rag or RAGEngine(use_llm=use_llm)
        self.sink = sink or build_business_sink()
        self.runs: Dict[str, RunState] = {}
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

    def run(self, payload: Dict[str, Any]) -> RunState:
        state = RunState(
            run_id=uuid.uuid4().hex[:12],
            workflow_id=self.definition["id"],
            context={"payload": payload},
        )
        self.runs[state.run_id] = state
        self._execute(state, self.definition["entry"])
        return state

    def resume(self, run_id: str, decision: str, note: str = "") -> RunState:
        state = self.runs.get(run_id)
        if not state or state.status != "paused":
            raise WorkflowError("流程不存在或不在等待复核状态")
        if decision not in ("approve", "reject"):
            raise WorkflowError("decision 只能是 approve 或 reject")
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

    def _h_extract(self, state: RunState, node: Dict[str, Any], note: str) -> Dict[str, Any]:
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
