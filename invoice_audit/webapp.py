"""零第三方依赖的本地 Web 服务，实现 REST 契约 v1 及其 AI 能力扩展。

页面（包括用 file:// 直接打开的静态页）可以填写任意 Base URL 连接本服务，
因此这里默认开启 CORS 并处理 OPTIONS 预检。接口定义见 docs/backend-contract.md。

这不是生产级服务：默认只绑定回环地址，不提供认证，不要暴露到公网。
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
        """切换 AI / 规则模式时重建抽取器、向量索引与流程引擎。"""
        self.use_llm = bool(use_llm)
        self.agent = AuditAgent(use_llm=self.use_llm)
        self.rag = RAGEngine(use_llm=self.use_llm)
        sink = build_business_sink()
        self.workflows: Dict[str, WorkflowEngine] = {
            key: WorkflowEngine(definition, rag=self.rag, sink=sink, use_llm=self.use_llm)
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
        return {
            "use_llm": self.server.use_llm,  # type: ignore[attr-defined]
            "ai_mode": "llm" if self.server.use_llm else "rules",  # type: ignore[attr-defined]
            "rag_embedder": self.server.rag.mode,  # type: ignore[attr-defined]
            "rag_chunks": self.server.rag.chunk_count(),  # type: ignore[attr-defined]
            "business_sink": (
                next(iter(self.server.workflows.values())).sink.name  # type: ignore[attr-defined]
                if self.server.workflows else "none"  # type: ignore[attr-defined]
            ),
        }

    def do_OPTIONS(self) -> None:  # noqa: N802
        """CORS 预检：不发响应体，必须带上允许的来源与方法。"""
        self._send(204, b"", "text/plain; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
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
                "rag": {"embedder": info["rag_embedder"], "chunks": info["rag_chunks"]},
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
        report = self.server.agent.audit(payload)  # type: ignore[attr-defined]
        self._json(report.to_dict())

    def log_message(self, fmt: str, *args: Any) -> None:
        # 保持控制台干净，只在出错时输出
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            super().log_message(fmt, *args)


def serve(host: str = "127.0.0.1", port: int = 8000, cors_origins: str = "*") -> int:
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
