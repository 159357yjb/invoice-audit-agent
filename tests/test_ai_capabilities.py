"""RAG、工作流与 AI 扩展接口的测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invoice_audit.rag import (  # noqa: E402
    DOC_DIR, LocalEmbedder, RAGEngine, RemoteEmbedder, cosine,
    default_doc_dir, remote_embedding_enabled, split_document,
)
from invoice_audit.webapp import DemoHandler, DemoServer, read_samples  # noqa: E402
from invoice_audit.workflow import (  # noqa: E402
    LANGGRAPH_WORKFLOW_AVAILABLE, InMemoryBusinessSink, WorkflowEngine,
    WorkflowError, list_definitions, load_definitions,
)


def sample_text(name: str) -> str:
    return next(item["raw_text"] for item in read_samples() if item["name"] == name)


class RagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = RAGEngine()

    def test_index_has_chunks_from_all_documents(self):
        # langgraph 后端存的是 LangChain Document，溯源字段在 metadata 里
        docs = {
            getattr(chunk, "doc_id", None) or chunk.metadata.get("doc_id")
            for chunk in self.engine.store.chunks
        }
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

    def test_single_h1_document_is_indexed(self):
        """真实制度文档常写成「一级标题 + 正文」，不能整篇被跳过。"""
        chunks = split_document(
            "only", "only",
            "# 验证条款\n\n差旅交通凭据须在行程结束后五个工作日内提交。\n",
        )
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].section, "验证条款")
        self.assertIn("五个工作日", chunks[0].text)

    def test_plain_text_document_is_indexed(self):
        chunks = split_document("plain", "plain", "差旅交通凭据须在行程结束后五个工作日内提交。")
        self.assertEqual(len(chunks), 1)

    def test_h1_intro_skipped_when_subsections_exist(self):
        text = "# 报销制度\n\n这是文档说明段。\n\n## P-001 额度\n\n餐饮不超过 300 元。\n"
        chunks = split_document("policy", "policy", text)
        self.assertEqual([chunk.section for chunk in chunks], ["P-001 额度"])

    def test_external_doc_dir_builds_searchable_index(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "only.md"
            path.write_text(
                "# 验证条款\n\n差旅交通凭据须在行程结束后五个工作日内提交。\n",
                encoding="utf-8",
            )
            engine = RAGEngine(doc_dir=Path(folder))
            self.assertEqual(engine.chunk_count(), 1)
            hits = engine.retrieve("差旅交通凭据几天内提交", 2)
            self.assertTrue(hits)
            # 纯 h1 文档两种后端的 section 取值不同（local 取标题 / langgraph 取文件名），
            # 但都必须把正文索引进去并检索得到——这才是本测试的意图
            self.assertTrue(
                "五个工作日" in hits[0]["text"] or "验证条款" in hits[0]["section"]
            )


class _EmbeddingHandler(BaseHTTPRequestHandler):
    received: dict = {}

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0) or 0)
        self.rfile.read(length)
        _EmbeddingHandler.received = {
            "auth": self.headers.get("Authorization"),
            "path": self.path,
        }
        body = json.dumps({"data": [{"embedding": [0.1, 0.2, 0.3]}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RagSourceTests(unittest.TestCase):
    """密钥与知识库来源：独立配置、本地免密端点、仓库外语料。"""

    EMPTY = {
        "INVOICE_LLM_API_KEY": "",
        "INVOICE_LLM_BASE_URL": "https://api.openai.com/v1",
        "INVOICE_EMBEDDING_BASE_URL": "",
        "INVOICE_EMBEDDING_API_KEY": "",
        "INVOICE_DOC_DIR": "",
    }

    def test_no_key_and_no_endpoint_means_no_remote_call(self):
        with patch.dict(os.environ, self.EMPTY):
            self.assertFalse(remote_embedding_enabled())
            self.assertEqual(RAGEngine(use_llm=True).mode, "local-hash")

    def test_embedding_config_is_independent_from_chat_config(self):
        with patch.dict(os.environ, self.EMPTY, clear=False):
            with patch.dict(os.environ, {
                "INVOICE_LLM_BASE_URL": "https://chat.example/v1",
                "INVOICE_LLM_API_KEY": "chat-key",
                "INVOICE_EMBEDDING_BASE_URL": "https://embed.example/v1",
                "INVOICE_EMBEDDING_API_KEY": "embed-key",
                "INVOICE_EMBEDDING_MODEL": "my-embed",
            }):
                embedder = RemoteEmbedder()
                self.assertEqual(embedder.base_url, "https://embed.example/v1")
                self.assertEqual(embedder.api_key, "embed-key")
                self.assertEqual(embedder.model, "my-embed")
                self.assertTrue(remote_embedding_enabled())

    def test_falls_back_to_chat_config_when_embedding_not_set(self):
        with patch.dict(os.environ, self.EMPTY, clear=False):
            with patch.dict(os.environ, {
                "INVOICE_LLM_BASE_URL": "https://chat.example/v1",
                "INVOICE_LLM_API_KEY": "chat-key",
            }):
                embedder = RemoteEmbedder()
                self.assertEqual(embedder.base_url, "https://chat.example/v1")
                self.assertEqual(embedder.api_key, "chat-key")

    def test_local_endpoint_works_without_api_key(self):
        server = HTTPServer(("127.0.0.1", 0), _EmbeddingHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d/v1" % server.server_address[1]
        try:
            with patch.dict(os.environ, self.EMPTY):
                vector = RemoteEmbedder(base_url=base, api_key="").embed("测试条款")
                self.assertEqual(vector, [0.1, 0.2, 0.3])
                self.assertIsNone(_EmbeddingHandler.received["auth"])
                self.assertEqual(_EmbeddingHandler.received["path"], "/v1/embeddings")

            RemoteEmbedder(base_url=base, api_key="local-key").embed("测试条款")
            self.assertEqual(_EmbeddingHandler.received["auth"], "Bearer local-key")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_missing_key_raises_instead_of_hitting_public_endpoint(self):
        from invoice_audit.rag import EmbeddingUnavailable
        with patch.dict(os.environ, self.EMPTY):
            with self.assertRaises(EmbeddingUnavailable):
                RemoteEmbedder().embed("测试条款")

    def test_doc_dir_can_point_outside_the_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "policy.md").write_text(
                "## X-001 测试条款\n\n差旅交通报销不得超过 500 元，超额需书面说明。\n",
                encoding="utf-8",
            )
            # 这个用例只有 1 段极短文档，相似度天生偏低；显式关掉命中闸门，
            # 让它只验证 INVOICE_DOC_DIR 外部路径能力，不受全局阈值影响。
            with patch.dict(os.environ, {"INVOICE_DOC_DIR": folder, "INVOICE_RAG_MIN_SCORE": "0"}):
                self.assertEqual(default_doc_dir(), Path(folder))
                engine = RAGEngine()
                self.assertEqual(engine.doc_dir, Path(folder))
                self.assertEqual(engine.chunk_count(), 1)
                self.assertIn("X-001", engine.retrieve("差旅报销额度", 1)[0]["section"])

    def test_default_corpus_is_bundled_synthetic_docs(self):
        with patch.dict(os.environ, {"INVOICE_DOC_DIR": ""}):
            engine = RAGEngine()
            self.assertEqual(engine.doc_dir, DOC_DIR)
            self.assertEqual(engine.mode, "local-hash")
            self.assertGreater(engine.chunk_count(), 15)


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

    @unittest.skipUnless(LANGGRAPH_WORKFLOW_AVAILABLE, "LangGraph 可选依赖未安装")
    def test_langgraph_matches_local_verdict_and_branches(self):
        """同一票据在两种编排后端上必须得出相同结论和业务分支。"""
        for name in ("normal.json", "stale_date.json", "duplicate.json"):
            local = WorkflowEngine(self.definitions["expense-review"]).run(
                {"raw_text": sample_text(name), "source": name}
            )
            graph = WorkflowEngine(
                self.definitions["expense-review"], backend="langgraph"
            ).run({"raw_text": sample_text(name), "source": name})
            self.assertEqual(local.verdict, graph.verdict, name)
            self.assertEqual(local.status, graph.status, name)
            self.assertEqual(
                [item.node for item in local.trace],
                [item.node for item in graph.trace],
                name,
            )
            self.assertEqual(graph.to_dict()["engine"], "langgraph")
            self.assertTrue(graph.to_dict()["checkpoint"]["thread_id"])

    @unittest.skipUnless(LANGGRAPH_WORKFLOW_AVAILABLE, "LangGraph 可选依赖未安装")
    def test_langgraph_human_resume_writes_back_once(self):
        sink = InMemoryBusinessSink()
        engine = WorkflowEngine(
            self.definitions["expense-review"], sink=sink, backend="langgraph"
        )
        state = engine.run({"raw_text": sample_text("stale_date.json")})
        self.assertEqual(state.status, "paused")
        self.assertEqual(len(sink.records), 0)
        resumed = engine.resume(state.run_id, "approve", "已核实")
        self.assertEqual(resumed.status, "completed")
        self.assertEqual(resumed.verdict, "pass")
        self.assertEqual(len(sink.records), 1)
        with self.assertRaises(WorkflowError):
            engine.resume(state.run_id, "approve")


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
        self.assertEqual(body["workflow"]["backend"], "local")
        self.assertEqual(body["rag"]["embedder"], "local-hash")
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
