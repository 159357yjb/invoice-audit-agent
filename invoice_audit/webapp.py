"""零第三方依赖的本地 Web 演示服务。

只用 Python 标准库 http.server，直接调用 AuditAgent，方便本地演示与截图。
这不是生产级服务：仅绑定回环地址，不提供认证，不要暴露到公网。
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlparse

from . import __version__
from .agent import AuditAgent

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
SAMPLE_DIR = ROOT / "data" / "samples"


def read_samples() -> list:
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


class DemoServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler) -> None:
        self.agent = AuditAgent()
        super().__init__(address, handler)


class DemoHandler(BaseHTTPRequestHandler):
    server_version = "InvoiceAuditDemo/" + __version__

    def _send(self, status: int, body: Any, content_type: str) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj: Any, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self._json({"error": "file not found"}, 404)
            return
        self._send(200, path.read_bytes(), content_type)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._file(WEB_DIR / "index.html", "text/html; charset=utf-8")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        elif path == "/api/health":
            self._json({"status": "ok", "mode": "live", "version": __version__})
        elif path == "/api/samples":
            self._json({"samples": read_samples()})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/reset":
            self.server.agent = AuditAgent()  # type: ignore[attr-defined]
            self._json({"status": "reset"})
            return
        if path != "/api/audit":
            self._json({"error": "not found"}, 404)
            return

        length = int(self.headers.get("Content-Length", 0) or 0)
        try:
            payload: Dict[str, Any] = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json({"error": "invalid JSON body"}, 400)
            return
        if not isinstance(payload, dict) or not str(payload.get("raw_text", "")).strip():
            self._json({"error": "raw_text is required"}, 400)
            return
        payload.setdefault("source", "网页输入")
        report = self.server.agent.audit(payload)  # type: ignore[attr-defined]
        self._json(report.to_dict())

    def log_message(self, fmt: str, *args: Any) -> None:
        # 保持控制台干净，只在出错时输出
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            super().log_message(fmt, *args)


def serve(host: str = "127.0.0.1", port: int = 8000) -> int:
    httpd = DemoServer((host, port), DemoHandler)
    print("演示页已启动：http://%s:%d" % (host, port))
    print("按 Ctrl+C 停止服务")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        httpd.server_close()
    return 0
