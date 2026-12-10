"""REST 契约 v1 的参考实现：Python 标准库 http.server，零第三方依赖。

【它对外提供什么】
    ENDPOINTS 字典是完整清单，共 11 个端点（mode 同时支持 GET 与 POST）：
      GET  /api/health          运行态：ai_mode、向量引擎、切片数、端点表
      GET  /api/samples         6 个合成票据样本
      GET  /api/invoices        模拟业务系统的待审单据列表
      GET  /api/workflows       流程定义清单
      GET  /api/workflow/runs/{id}  查询流程实例状态
      GET  /api/mode            当前是 llm 还是 rules 模式
      POST /api/audit           单票审核 → 裸 AuditReport JSON
      POST /api/rag/ask         制度问答 → 答案 + sources 引用
      POST /api/workflow/run    启动流程 → trace / verdict / 可能 paused
      POST /api/workflow/resume 人工复核后恢复流程
      POST /api/reset           清空内存状态（管理接口）
      POST /api/mode            切换 AI / 规则模式（管理接口）
    另外 GET / 直接返回 web/index.html 单文件离线页面。

【状态都挂在哪】
    DemoServer 是 ThreadingHTTPServer 的子类，启动时 rebuild() 创建
    AuditAgent、RAGEngine、每份流程定义的 WorkflowEngine，全放在进程内存。
    所以：查重指纹、流程实例、暂停状态、回写回执、向量索引
    **重启即丢**；POST /api/reset 与 POST /api/mode 也会重建并清空它们。
    样本、制度、流程定义、history.json 都从磁盘只读加载，不受影响。

【CORS 为什么默认全开】
    web/index.html 常被双击用 file:// 打开，此时 Origin 是 null；
    页面还能填任意 Base URL 连别处起的服务。因此默认允许任意来源，
    并单独实现 do_OPTIONS() 处理预检。正式部署应用 --cors-origin 收紧。

【安全边界（很重要）】
    本服务没有认证、没有 TLS、没有限流，只默认绑 127.0.0.1，
    还带有 /api/reset 和 POST /api/mode 这类管理接口。
    所以三端架构里**浏览器不直接访问 8000**：Vue 只调同源 Java 网关 8080，
    由 Java 转发到这里，并刻意不暴露那两个管理接口（实测返回 404）。
    接口字段与别名约定见 docs/backend-contract.md。
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import __version__
from .agent import AuditAgent
from .rag import RAGEngine
from .workflow import (
    WorkflowEngine,
    WorkflowError,
    build_business_sink,
    list_definitions,
    load_definitions,
)

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
SAMPLE_DIR = ROOT / "data" / "samples"

CONTRACT_VERSION = "v1"


def default_ai_mode() -> bool:
    """配好密钥后，可用 INVOICE_DEFAULT_AI_MODE=1 让服务启动即进入 AI 模式。

    默认保持规则模式，确保没有密钥时 clone 下来开箱即跑；模型不可用时各节点
    仍会自行降级并在报告里留痕。
    """
    return os.getenv("INVOICE_DEFAULT_AI_MODE", "").strip().lower() in ("1", "true", "yes", "on")


ENDPOINTS = {
    "health": "GET /api/health",
    "samples": "GET /api/samples",
    "invoices": "GET /api/invoices",
    "audit": "POST /api/audit",
    "reset": "POST /api/reset",
    "mode": "GET|POST /api/mode",
    "workflows": "GET /api/workflows",
    "workflow_run": "POST /api/workflow/run",
    "workflow_resume": "POST /api/workflow/resume",
    "workflow_status": "GET /api/workflow/runs/{run_id}",
    "rag_ask": "POST /api/rag/ask",
}


def read_samples() -> List[Dict[str, Any]]:
    """读取合成票据样本，供页面下拉框使用。"""
    items = []
    for path in sorted(SAMPLE_DIR.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        items.append({
            "name": path.name,
            "label": path.stem.replace("_", " "),
            "note": payload.get("note", ""),
            "raw_text": payload.get("raw_text", ""),
        })
    return items


def read_backend_invoices() -> List[Dict[str, Any]]:
    """模拟业务系统里的「待审单据列表」。

    真实后端把它换成数据库查询即可，返回结构保持一致就能被页面直接消费。
    """
    return [
        {
            "id": "DEMO-%03d" % index,
            "name": "backend:" + item["name"],
            "label": "[后端] " + item["label"],
            "note": item["note"],
            "raw_text": item["raw_text"],
        }
        for index, item in enumerate(read_samples(), 1)
    ]


class DemoServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, cors_origins: str = "*") -> None:
        self.cors_origins = cors_origins
        self.rebuild(use_llm=default_ai_mode())
        super().__init__(address, handler)

    def rebuild(self, use_llm: bool) -> None:
        """重建全部有状态组件：抽取器、规则引擎、向量索引、流程引擎。

        启动时调一次；POST /api/reset 和 POST /api/mode 也会调它。
        副作用要留意：重建会丢掉查重指纹、所有流程实例与暂停状态、
        回写回执，并重新跑一遍 embedding 建索引。
        这正是「数据只在内存里」的体现，生产环境需要外置状态。
        参数 use_llm 决定用 LLMExtractor 还是 RegexExtractor，
        并同步决定 RAGEngine 是否尝试远程 embedding。
        """
        self.use_llm = bool(use_llm)
        self.agent = AuditAgent(use_llm=self.use_llm)
        # 工作流按需建自己的 agent / RAG，避免每个流程重复建索引；
        # 单票审计仍使用上面的共享 agent。
        self.workflow_backend = (
            os.getenv("INVOICE_WORKFLOW_BACKEND", "local").strip().lower()
        )
        self.rag_backend = (
            os.getenv("INVOICE_RAG_BACKEND", "local").strip().lower()
        )
        self.rag = RAGEngine(use_llm=self.use_llm)
        sink = build_business_sink()
        self.workflows: Dict[str, WorkflowEngine] = {
            key: WorkflowEngine(
                definition, sink=sink, use_llm=self.use_llm,
                backend=self.workflow_backend, lazy=True,
            )
            for key, definition in load_definitions().items()
        }

    def find_run(self, run_id: str) -> Tuple[Optional[WorkflowEngine], Optional[Any]]:
        for engine in self.workflows.values():
            state = engine.get(run_id)
            if state:
                return engine, state
        return None, None


class DemoHandler(BaseHTTPRequestHandler):
    server_version = "InvoiceAuditDemo/" + __version__

    def _cors_allow_origin(self) -> str:
        """返回本次请求允许回写的 Origin；不允许时返回空串。

        '*' 便于本地演示（页面常以 file:// 打开，Origin 为 null）。
        生产环境应通过 --cors-origin 指定白名单。
        """
        configured = getattr(self.server, "cors_origins", "*")
        if configured == "*":
            return "*"
        origin = self.headers.get("Origin", "")
        allowed = [item.strip() for item in configured.split(",") if item.strip()]
        return origin if origin and origin in allowed else ""

    def _apply_cors(self) -> None:
        allow = self._cors_allow_origin()
        if allow:
            self.send_header("Access-Control-Allow-Origin", allow)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Max-Age", "600")

    def _send(self, status: int, body: Any, content_type: str) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._apply_cors()
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _json(self, obj: Any, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self._json({"error": "file not found"}, 404)
            return
        self._send(200, path.read_bytes(), content_type)

    def _read_json(self) -> Any:
        length = int(self.headers.get("Content-Length", 0) or 0)
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def _mode_info(self) -> Dict[str, Any]:
        """汇总当前运行态，供 /api/health 与 /api/mode 复用。

        ai_mode = llm / rules，rag_embedder 显示实际用的是哪种向量，
        rag_chunks 显示索引片段数，business_sink 显示回写目标。
        这几个字段是判断「是否真的在跑模型」的依据，不要只看配置。
        """
        workflow_engine = (
            next(iter(self.server.workflows.values())).engine_name
            if self.server.workflows else "none"
        )
        return {
            "use_llm": self.server.use_llm,  # type: ignore[attr-defined]
            "ai_mode": "llm" if self.server.use_llm else "rules",  # type: ignore[attr-defined]
            "rag_embedder": self.server.rag.mode,  # type: ignore[attr-defined]
            "rag_chunks": self.server.rag.chunk_count(),  # type: ignore[attr-defined]
            "rag_backend": self.server.rag.backend,  # type: ignore[attr-defined]
            "workflow_backend": workflow_engine,
            "business_sink": (
                next(iter(self.server.workflows.values())).sink.name  # type: ignore[attr-defined]
                if self.server.workflows else "none"  # type: ignore[attr-defined]
            ),
        }

    def do_OPTIONS(self) -> None:  # noqa: N802
        """CORS 预检：不发响应体，必须带上允许的来源与方法。"""
        self._send(204, b"", "text/plain; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        """只读接口路由：页面、运行态、样本、单据、流程清单与实例状态。

        全部返回裸 JSON（没有 code/msg 信封）—— 统一返回体是 Java 网关
        那一层的职责。/api/health 会把当前 ai_mode、向量引擎、切片数和
        端点清单一起返回，页面用它判断「是不是真的在跑模型」。
        """
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._file(WEB_DIR / "index.html", "text/html; charset=utf-8")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        elif path == "/api/health":
            info = self._mode_info()
            self._json({
                "status": "ok",
                "mode": "live",
                "service": "invoice-audit-agent",
                "version": __version__,
                "contract": CONTRACT_VERSION,
                "cors": self._cors_allow_origin() != "",
                "capabilities": ["rules", "rag", "workflow", "llm-optional"],
                "ai_mode": info["ai_mode"],
                "rag": {
                    "embedder": info["rag_embedder"],
                    "chunks": info["rag_chunks"],
                    "backend": info["rag_backend"],
                },
                "workflow": {"backend": info["workflow_backend"]},
                "endpoints": ENDPOINTS,
            })
        elif path == "/api/mode":
            self._json(self._mode_info())
        elif path == "/api/samples":
            self._json({"samples": read_samples()})
        elif path == "/api/invoices":
            self._json({"invoices": read_backend_invoices()})
        elif path == "/api/workflows":
            self._json({"workflows": list_definitions()})
        elif path.startswith("/api/workflow/runs/"):
            run_id = path.rsplit("/", 1)[-1]
            _, state = self.server.find_run(run_id)  # type: ignore[attr-defined]
            if not state:
                self._json({"error": "run not found"}, 404)
            else:
                self._json(state.to_dict())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        """写接口路由：审核、问答、流程运行/恢复，以及两个管理接口。

        前两个分支 /api/reset 与 /api/mode 属于管理操作；Java 网关
        刻意不转发它们，所以浏览器访问不到。其余分支都先校验 JSON body，
        再把请求交给 server 上挂着的 agent / rag / workflows 处理。
        最后的 /api/audit 支持只传 invoice_id：后端按 ID 补齐票据原文，
        方便真实业务系统不必把全文再传一遍。
        """
        path = urlparse(self.path).path
        if path == "/api/reset":
            self.server.rebuild(self.server.use_llm)  # type: ignore[attr-defined]
            self._json({"status": "reset"})
            return

        if path == "/api/mode":
            payload = self._read_json()
            if not isinstance(payload, dict):
                self._json({"error": "JSON body must be an object"}, 400)
                return
            self.server.rebuild(bool(payload.get("use_llm")))  # type: ignore[attr-defined]
            self._json({"status": "ok", **self._mode_info()})
            return

        if path == "/api/rag/ask":
            payload = self._read_json()
            if not isinstance(payload, dict) or not str(payload.get("question", "")).strip():
                self._json({"error": "question is required"}, 400)
                return
            answer = self.server.rag.answer(  # type: ignore[attr-defined]
                str(payload["question"]).strip(),
                use_llm=bool(payload.get("use_llm", self.server.use_llm)),  # type: ignore[attr-defined]
            )
            self._json(answer)
            return

        if path == "/api/workflow/run":
            payload = self._read_json()
            if not isinstance(payload, dict):
                self._json({"error": "JSON body must be an object"}, 400)
                return
            raw_text = str(payload.get("raw_text", "") or "").strip()
            if not raw_text:
                self._json({"error": "raw_text is required"}, 400)
                return
            workflow_id = str(payload.get("workflow_id", "") or "")
            engine = self.server.workflows.get(workflow_id)  # type: ignore[attr-defined]
            if engine is None:
                engine = next(iter(self.server.workflows.values()), None)  # type: ignore[attr-defined]
            if engine is None:
                self._json({"error": "no workflow definition found"}, 500)
                return
            state = engine.run({
                "raw_text": raw_text,
                "source": payload.get("source", "网页输入"),
                "invoice_id": payload.get("invoice_id", ""),
            })
            self._json(state.to_dict())
            return

        if path == "/api/workflow/resume":
            payload = self._read_json()
            if not isinstance(payload, dict):
                self._json({"error": "JSON body must be an object"}, 400)
                return
            run_id = str(payload.get("run_id", ""))
            engine, state = self.server.find_run(run_id)  # type: ignore[attr-defined]
            if not engine or not state:
                self._json({"error": "run not found"}, 404)
                return
            try:
                resumed = engine.resume(
                    run_id, str(payload.get("decision", "")), str(payload.get("note", "") or ""),
                )
            except WorkflowError as exc:
                self._json({"error": str(exc)}, 400)
                return
            self._json(resumed.to_dict())
            return

        if path != "/api/audit":
            self._json({"error": "not found"}, 404)
            return

        payload = self._read_json()
        if not isinstance(payload, dict):
            self._json({"error": "invalid JSON body"}, 400)
            return

        # 支持业务系统只传单据 ID，由后端补齐票据文本
        if not str(payload.get("raw_text", "")).strip() and payload.get("invoice_id"):
            match = next(
                (item for item in read_backend_invoices() if item["id"] == payload["invoice_id"]),
                None,
            )
            if match:
                payload["raw_text"] = match["raw_text"]
                payload.setdefault("source", match["name"])

        if not str(payload.get("raw_text", "")).strip():
            self._json({"error": "raw_text or invoice_id is required"}, 400)
            return
        payload.setdefault("source", payload.get("name") or "网页输入")
        # 单票审核走固定流水线（抽取→规则→制度→结论），不启动流程实例。
        # 返回的是裸 AuditReport JSON；Java 网关会再包一层 ApiResult 信封。
        report = self.server.agent.audit(payload)  # type: ignore[attr-defined]
        self._json(report.to_dict())

    def log_message(self, fmt: str, *args: Any) -> None:
        # 保持控制台干净，只在出错时输出
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            super().log_message(fmt, *args)


def serve(host: str = "127.0.0.1", port: int = 8000, cors_origins: str = "*") -> int:
    """启动 REST 服务并阻塞到 Ctrl+C，返回进程退出码。

    host 默认回环地址；cors_origins 默认 * 是为了方便 file:// 页面直连。
    DemoServer 构造时就会 rebuild() 建索引、加载流程定义，所以启动时
    若配了远程 embedding，会在这里实际发起向量化请求。
    """
    httpd = DemoServer((host, port), DemoHandler, cors_origins=cors_origins)
    print("演示服务已启动：http://%s:%d" % (host, port))
    print("页面里填写 Base URL：http://127.0.0.1:%d" % port)
    print("AI 能力：8 条规则 + 制度 RAG + 可配置工作流（默认规则模式，页面可切换 LLM）")
    print("CORS 允许来源：%s" % (cors_origins or "（未开启）"))
    print("按 Ctrl+C 停止服务")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        httpd.server_close()
    return 0
