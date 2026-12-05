"""模拟业务系统：用合成数据扮演「真实报销系统」的替身。

独立运行：python adapters/mock_business_system.py
默认 http://127.0.0.1:8100，仅绑定回环地址，无认证。

把它替换成真实系统时，只要保持 GET /api/invoices 与 POST /api/callback
两个接口的形状不变，AI 服务侧不用改任何代码。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DIR = ROOT / "data" / "samples"


def pending_invoices() -> List[Dict[str, Any]]:
    items = []
    for index, path in enumerate(sorted(SAMPLE_DIR.glob("*.json")), 1):
        payload = json.loads(path.read_text(encoding="utf-8"))
        items.append({
            "id": "BIZ-%03d" % index,
            "name": "business:" + path.name,
            "label": "[业务系统] " + path.stem.replace("_", " "),
            "note": payload.get("note", ""),
            "raw_text": payload.get("raw_text", ""),
            "status": "pending",
        })
    return items


class BusinessServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler) -> None:
        self.records: List[Dict[str, Any]] = []
        super().__init__(address, handler)


class BusinessHandler(BaseHTTPRequestHandler):
    server_version = "MockBusinessSystem/1.0"

    def _send(self, status: int, body: Any) -> None:
        data = (body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8"))
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(204, b"")

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/health":
            self._send(200, {
                "status": "ok", "role": "mock-business-system",
                "note": "合成数据替身，不代表任何真实业务系统",
                "endpoints": ["GET /api/invoices", "POST /api/callback", "GET /api/records"],
            })
        elif path == "/api/invoices":
            self._send(200, {"invoices": pending_invoices()})
        elif path == "/api/records":
            self._send(200, {"records": self.server.records})  # type: ignore[attr-defined]
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path != "/api/callback":
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send(400, {"error": "invalid JSON body"})
            return
        receipt = {
            "receipt": "BIZ-%04d" % (len(self.server.records) + 1),  # type: ignore[attr-defined]
            "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "body": payload,
        }
        self.server.records.append(receipt)  # type: ignore[attr-defined]
        self._send(200, {"status": "accepted", "receipt": receipt["receipt"]})

    def log_message(self, fmt: str, *args: Any) -> None:
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            super().log_message(fmt, *args)


def main() -> int:
    port = 8100
    httpd = BusinessServer(("127.0.0.1", port), BusinessHandler)
    print("模拟业务系统已启动：http://127.0.0.1:%d" % port)
    print("AI 服务回写地址：INVOICE_BUSINESS_CALLBACK_URL=http://127.0.0.1:%d/api/callback" % port)
    print("按 Ctrl+C 停止服务")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
