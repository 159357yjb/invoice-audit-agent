""".env 加载与配置优先级测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invoice_audit.cli import load_dotenv  # noqa: E402
from invoice_audit.webapp import default_ai_mode  # noqa: E402


class DotenvTests(unittest.TestCase):

    def make_env(self, content: str) -> Path:
        folder = tempfile.mkdtemp()
        path = Path(folder) / ".env"
        path.write_text(content, encoding="utf-8")

        def cleanup() -> None:
            path.unlink(missing_ok=True)
            Path(folder).rmdir()

        self.addCleanup(cleanup)
        return path

    def test_loads_values_strips_quotes_and_ignores_comments(self):
        path = self.make_env(
            "# 说明行\n\n"
            "INVOICE_LLM_API_KEY=abc123\n"
            'INVOICE_EMBEDDING_MODEL="my embed model"\n'
            "INVOICE_LLM_BASE_URL=https://example.test/v1?a=1\n"
            "EMPTY=\n"
        )
        with patch.dict(os.environ, {}, clear=True):
            count = load_dotenv(path)
            self.assertEqual(count, 4)
            self.assertEqual(os.environ["INVOICE_LLM_API_KEY"], "abc123")
            self.assertEqual(os.environ["INVOICE_EMBEDDING_MODEL"], "my embed model")
            self.assertEqual(os.environ["INVOICE_LLM_BASE_URL"], "https://example.test/v1?a=1")
            self.assertEqual(os.environ["EMPTY"], "")

    def test_existing_shell_variables_take_precedence(self):
        path = self.make_env("INVOICE_LLM_API_KEY=from-file\nINVOICE_DOC_DIR=/from/file\n")
        with patch.dict(os.environ, {"INVOICE_LLM_API_KEY": "from-shell"}, clear=True):
            count = load_dotenv(path)
            self.assertEqual(count, 1)
            self.assertEqual(os.environ["INVOICE_LLM_API_KEY"], "from-shell")
            self.assertEqual(os.environ["INVOICE_DOC_DIR"], "/from/file")

    def test_missing_file_is_a_noop(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(load_dotenv(Path(folder) / "nope.env"), 0)

    def test_real_env_is_gitignored_and_only_example_is_shipped(self):
        self.assertTrue((ROOT / ".env.example").is_file())
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".env", ignored)


class DefaultAiModeTests(unittest.TestCase):

    def test_default_is_rules_without_env(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(default_ai_mode())

    def test_truthy_values_enable_ai(self):
        for value in ("1", "true", "YES", "On", " 1 "):
            with patch.dict(os.environ, {"INVOICE_DEFAULT_AI_MODE": value}, clear=True):
                self.assertTrue(default_ai_mode(), value)

    def test_other_values_keep_rules(self):
        for value in ("", "0", "false", "no", "off"):
            with patch.dict(os.environ, {"INVOICE_DEFAULT_AI_MODE": value}, clear=True):
                self.assertFalse(default_ai_mode(), value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
