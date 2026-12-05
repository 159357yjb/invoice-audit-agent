"""RAG、工作流与 AI 扩展接口的测试。"""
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

from invoice_audit.rag import LocalEmbedder, RAGEngine, cosine  # noqa: E402
from invoice_audit.webapp import DemoHandler, DemoServer, read_samples  # noqa: E402
from invoice_audit.workflow import (  # noqa: E402
    InMemoryBusinessSink, WorkflowEngine, WorkflowError, list_definitions, load_definitions,
)


def sample_text(name: str) -> str:
    return next(item["raw_text"] for item in read_samples() if item["name"] == name)


class RagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = RAGEngine()

    def test_index_has_chunks_from_all_documents(self):
        docs = {chunk.doc_id for chunk in self.engine.store.chunks}
        self.assertGreater(self.engine.chunk_count(), 15)
        self.assertEqual(self.engine.mode, "local-hash")
        self.assertIn("expense_policy", docs)
        self.assertIn("contract_guide", docs)
        self.assertIn("archive_rule", docs)

    def test_retrieval_hits_expected_clauses(self):
        cases = [
            ("餐饮招待费最多能报多少", "P-001"),
            ("合同付款条件怎么约定", "C-001"),
            ("档案保管多少年", "A-003"),
            ("发票重复报销怎么处理", "P-004"),
        ]
        for question, expected in cases:
            hits = self.engine.retrieve(question, 3)
            self.assertTrue(hits, question)
            self.assertIn(expected, " ".join(hit["section"] for hit in hits), question)

    def test_answer_returns_sources_and_mode(self):
        result = self.engine.answer("餐饮费超额怎么办")
        self.assertEqual(result["mode"], "extractive")
        self.assertTrue(result["sources"])
        self.assertIn("检索到", result["answer"])
        source = result["sources"][0]
        for key in ("chunk_id", "section", "text", "score"):
            self.assertIn(key, source)

    def test_local_embedder_is_normalized(self):
        embedder = LocalEmbedder()
        vector = embedder.embed("餐饮报销制度")
        self.assertEqual(cosine(vector, vector) > 0.99, True)
        self.assertEqual(len(vector), 256)


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.definitions = load_definitions()

    def test_definitions_are_loaded(self):
        ids = [item["id"] for item in list_definitions()]
        self.assertIn("expense-review", ids)
        self.assertIn("quick-review", ids)

    def test_pass_goes_straight_to_callback(self):
        sink = InMemoryBusinessSink()
        engine = WorkflowEngine(self.definitions["expense-review"], sink=sink)
        state = engine.run({"raw_text": sample_text("normal.json"), "source": "normal.json"})
        self.assertEqual(state.status, "completed")
        self.assertEqual(state.verdict, "pass")
        self.assertEqual(state.trace[-1].node, "callback")
        self.assertEqual(len(sink.records), 1)
        self.assertTrue(state.context["rag_hits"])
        self.assertTrue(state.context["report"]["checks"])

    def test_review_pauses_then_resumes(self):
        engine = WorkflowEngine(self.definitions["expense-review"])
        state = engine.run({"raw_text": sample_text("stale_date.json"), "source": "stale_date.json"})
        self.assertEqual(state.status, "paused")
        self.assertEqual(state.verdict, "review")
        self.assertEqual(state.current_node, "human")
        self.assertTrue(state.resume_token)
        resumed = engine.resume(state.run_id, "approve", "已核实开票日期")
        self.assertEqual(resumed.status, "completed")
        self.assertEqual(resumed.verdict, "pass")
        self.assertIn("resumed", [item.status for item in resumed.trace])
        self.assertIsNotNone(resumed.context["receipt"])

    def test_reject_branch_skips_human_review(self):
        engine = WorkflowEngine(self.definitions["expense-review"])
        state = engine.run({"raw_text": sample_text("duplicate.json"), "source": "duplicate.json"})
        self.assertEqual(state.verdict, "reject")
        self.assertNotIn("human", [item.node for item in state.trace])

    def test_quick_workflow_has_no_human_node(self):
        engine = WorkflowEngine(self.definitions["quick-review"])
        state = engine.run({"raw_text": sample_text("normal.json"), "source": "normal.json"})
        self.assertEqual(state.status, "completed")
        self.assertEqual(len(state.trace), 5)

    def test_invalid_resume_raises(self):
        engine = WorkflowEngine(self.definitions["expense-review"])
        with self.assertRaises(WorkflowError):
            engine.resume("not-exist", "approve")
        state = engine.run({"raw_text": sample_text("stale_date.json")})
        with self.assertRaises(WorkflowError):
            engine.resume(state.run_id, "maybe")

    def test_trace_records_node_timing_and_summary(self):
        state = WorkflowEngine(self.definitions["expense-review"]).run(
            {"raw_text": sample_text("normal.json")}
        )
        for item in state.trace:
            self.assertTrue(item.label)
            self.assertTrue(item.summary)
            self.assertGreaterEqual(item.duration_ms, 0)
        self.assertEqual(state.context["explain_mode"], "template")


class AiApiTests(unittest.TestCase):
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

    def call(self, path: str, method: str = "GET", payload=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=data,
            headers={"Content-Type": "application/json", "Origin": "null"}, method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                return response.status, response.headers, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, json.loads(exc.read().decode("utf-8"))

    def test_health_declares_ai_capabilities(self):
        status, headers, body = self.call("/api/health")
        self.assertEqual(status, 200)
        self.assertIn("rag", body["capabilities"])
        self.assertIn("workflow", body["capabilities"])
        self.assertEqual(body["ai_mode"], "rules")
        self.assertGreater(body["rag"]["chunks"], 0)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")

    def test_workflows_endpoint(self):
        status, _, body = self.call("/api/workflows")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["workflows"]), 2)

    def test_rag_ask_endpoint(self):
        status, _, body = self.call("/api/rag/ask", "POST", {"question": "餐饮费超额怎么办"})
        self.assertEqual(status, 200)
        self.assertTrue(body["sources"])
        self.assertIn("mode", body)
        status, _, bad = self.call("/api/rag/ask", "POST", {})
        self.assertEqual(status, 400)
        self.assertIn("error", bad)

    def test_workflow_run_and_query(self):
        status, _, body = self.call("/api/workflow/run", "POST", {
            "raw_text": sample_text("normal.json"), "workflow_id": "expense-review",
        })
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "completed")
        self.assertTrue(body["trace"])
        status, _, fetched = self.call("/api/workflow/runs/" + body["run_id"])
        self.assertEqual(status, 200)
        self.assertEqual(fetched["run_id"], body["run_id"])

    def test_workflow_pause_and_resume_endpoints(self):
        _, _, body = self.call("/api/workflow/run", "POST", {
            "raw_text": sample_text("stale_date.json"), "workflow_id": "expense-review",
        })
        self.assertEqual(body["status"], "paused")
        status, _, resumed = self.call("/api/workflow/resume", "POST", {
            "run_id": body["run_id"], "decision": "reject", "note": "超时不予受理",
        })
        self.assertEqual(status, 200)
        self.assertEqual(resumed["verdict"], "reject")
        self.assertEqual(resumed["status"], "completed")

    def test_mode_switch_and_reset(self):
        status, _, body = self.call("/api/mode", "POST", {"use_llm": True})
        self.assertEqual(status, 200)
        self.assertEqual(body["ai_mode"], "llm")
        status, _, readback = self.call("/api/mode")
        self.assertEqual(readback["use_llm"], True)
        status, _, restored = self.call("/api/mode", "POST", {"use_llm": False})
        self.assertEqual(restored["ai_mode"], "rules")
        self.assertEqual(self.call("/api/reset", "POST", {})[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
