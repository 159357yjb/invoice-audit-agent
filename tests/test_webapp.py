"""Web 演示服务的接口测试：python -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invoice_audit.webapp import DemoHandler, DemoServer, read_samples  # noqa: E402


class WebAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = DemoServer(("127.0.0.1", 0), DemoHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=3)

    def setUp(self) -> None:
        # 每个用例前清空查重指纹，避免用例间互相影响
        self.post("/api/reset", {})

    def url(self, path: str) -> str:
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def get(self, path: str):
        with urllib.request.urlopen(self.url(path), timeout=5) as response:
            return response.status, response.headers.get_content_type(), response.read()

    def post(self, path: str, payload: dict):
        request = urllib.request.Request(
            self.url(path),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def request(self, path: str, method: str = "GET", payload=None, headers=None):
        """返回 (status, headers, body)，用于检查 CORS 头与预检响应。"""
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request_headers = {"Content-Type": "application/json"}
        request_headers.update(headers or {})
        request = urllib.request.Request(
            self.url(path), data=data, headers=request_headers, method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def sample(self, name: str) -> str:
        return next(item["raw_text"] for item in read_samples() if item["name"] == name)

    def test_health(self):
        status, _, body = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["mode"], "live")

    def test_samples_endpoint(self):
        status, _, body = self.get("/api/samples")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["samples"]), 6)
        self.assertIn("raw_text", payload["samples"][0])

    def test_index_page_is_served(self):
        status, content_type, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "text/html")
        self.assertIn(b"invoice-audit-agent", body)
        # 首页已切换为 web/vue/index.html（新版控制台），不再内置 BEGIN DEMO DATA 假数据；
        # 断言新版页面真实存在的锚点：BPMN 设计器 vendor 依赖与两级审批节点。
        self.assertIn(b"vendor/bpmn/bpmn-modeler", body)

    def test_audit_normal(self):
        status, report = self.post("/api/audit", {
            "raw_text": self.sample("normal.json"), "source": "normal.json",
        })
        self.assertEqual(status, 200)
        self.assertEqual(report["verdict"], "pass")
        self.assertEqual(len(report["checks"]), 8)
        self.assertTrue(report["policy_refs"])

    def test_audit_duplicate(self):
        status, report = self.post("/api/audit", {
            "raw_text": self.sample("duplicate.json"),
        })
        failed = {item["rule"] for item in report["checks"] if not item["passed"]}
        self.assertEqual(status, 200)
        self.assertEqual(report["verdict"], "reject")
        self.assertIn("duplicate", failed)

    def test_repeated_submission_is_caught_then_reset(self):
        raw = self.sample("normal.json")
        first = self.post("/api/audit", {"raw_text": raw})[1]
        second = self.post("/api/audit", {"raw_text": raw})[1]
        self.assertEqual(first["verdict"], "pass")
        self.assertEqual(second["verdict"], "reject")
        self.post("/api/reset", {})
        third = self.post("/api/audit", {"raw_text": raw})[1]
        self.assertEqual(third["verdict"], "pass")

    def test_missing_raw_text_is_rejected(self):
        request = urllib.request.Request(
            self.url("/api/audit"),
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_unknown_path_returns_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/api/nope")
        self.assertEqual(ctx.exception.code, 404)

    def test_health_declares_contract_v1(self):
        status, _, body = self.get("/api/health")
        info = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(info["status"], "ok")
        self.assertEqual(info["contract"], "v1")
        self.assertTrue(info["cors"])
        self.assertEqual(info["endpoints"]["audit"], "POST /api/audit")
        self.assertIn("invoices", info["endpoints"])

    def test_options_preflight_returns_cors_headers(self):
        status, headers, body = self.request(
            "/api/audit", method="OPTIONS",
            headers={
                "Origin": "null",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", headers.get("Access-Control-Allow-Methods", ""))
        self.assertIn("Content-Type", headers.get("Access-Control-Allow-Headers", ""))

    def test_cors_header_present_on_get_and_post(self):
        _, get_headers, _ = self.request("/api/health", headers={"Origin": "null"})
        self.assertEqual(get_headers.get("Access-Control-Allow-Origin"), "*")
        _, post_headers, _ = self.request(
            "/api/audit", method="POST",
            payload={"raw_text": self.sample("normal.json")},
            headers={"Origin": "null"},
        )
        self.assertEqual(post_headers.get("Access-Control-Allow-Origin"), "*")

    def test_invoices_endpoint(self):
        status, _, body = self.get("/api/invoices")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["invoices"]), 6)
        self.assertTrue(payload["invoices"][0]["id"].startswith("DEMO-"))
        self.assertIn("raw_text", payload["invoices"][0])

    def test_audit_accepts_invoice_id_only(self):
        _, _, body = self.get("/api/invoices")
        invoices = json.loads(body)["invoices"]
        normal = next(item for item in invoices if item["name"].endswith("normal.json"))
        status, report = self.post("/api/audit", {"invoice_id": normal["id"]})
        self.assertEqual(status, 200)
        self.assertEqual(report["verdict"], "pass")
        self.assertEqual(len(report["checks"]), 8)

    def test_audit_rejects_empty_body(self):
        status, _, body = self.request("/api/audit", method="POST", payload={})
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body))

    def test_cors_whitelist_blocks_other_origins(self):
        httpd = DemoServer(
            ("127.0.0.1", 0), DemoHandler, cors_origins="http://allowed.example",
        )
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            blocked = urllib.request.Request(
                "http://127.0.0.1:%d/api/health" % port,
                headers={"Origin": "http://other.example"}, method="GET",
            )
            with urllib.request.urlopen(blocked, timeout=5) as response:
                self.assertIsNone(response.headers.get("Access-Control-Allow-Origin"))
            allowed = urllib.request.Request(
                "http://127.0.0.1:%d/api/health" % port,
                headers={"Origin": "http://allowed.example"}, method="GET",
            )
            with urllib.request.urlopen(allowed, timeout=5) as response:
                self.assertEqual(
                    response.headers.get("Access-Control-Allow-Origin"),
                    "http://allowed.example",
                )
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
