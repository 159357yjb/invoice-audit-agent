"""规则与链路的回归测试：python -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invoice_audit import AuditAgent, Verdict  # noqa: E402
from invoice_audit.extractor import RegexExtractor, normalize_date  # noqa: E402
from invoice_audit.models import Invoice  # noqa: E402
from invoice_audit.policy import PolicyStore  # noqa: E402
from invoice_audit.report import to_json, to_markdown  # noqa: E402
from invoice_audit import rules as rules_module  # noqa: E402

TODAY = date(2026, 12, 5)


def sample(name: str) -> dict:
    path = ROOT / "data" / "samples" / (name + ".json")
    return json.loads(path.read_text(encoding="utf-8"))


def agent() -> AuditAgent:
    return AuditAgent(today=TODAY)


class ExtractorTests(unittest.TestCase):
    def test_regex_extracts_all_fields(self):
        inv = RegexExtractor().extract(sample("normal"))
        self.assertEqual(inv.code, "011002100111")
        self.assertEqual(inv.number, "02400210011100000001")
        self.assertEqual(inv.issue_date, "2026-11-20")
        self.assertEqual(inv.category, "meal")
        self.assertEqual(inv.amount, 283.02)
        self.assertEqual(inv.tax, 16.98)
        self.assertEqual(inv.total, 300.00)
        self.assertEqual(inv.buyer_tax_id, "91310000MA1FL0XY2B")
        self.assertEqual(inv.extractor, "regex")

    def test_date_normalization(self):
        self.assertEqual(normalize_date("2026年11月20日"), "2026-11-20")
        self.assertEqual(normalize_date("2026/3/5"), "2026-03-05")
        self.assertEqual(normalize_date("not-a-date"), "not-a-date")

    def test_from_dict_ignores_unknown_fields(self):
        inv = Invoice.from_dict({"number": "123", "internal_secret": "x"})
        self.assertEqual(inv.number, "123")
        self.assertFalse(hasattr(inv, "internal_secret"))

    def test_fingerprint_is_stable(self):
        a = Invoice(code="A", number="1")
        b = Invoice(code="A", number="1")
        c = Invoice(code="A", number="2")
        self.assertEqual(a.fingerprint(), b.fingerprint())
        self.assertNotEqual(a.fingerprint(), c.fingerprint())


class AuditTests(unittest.TestCase):
    def test_normal_passes(self):
        report = agent().audit(sample("normal"))
        self.assertEqual(report.verdict, Verdict.PASS)
        self.assertTrue(all(item.passed for item in report.checks))

    def test_duplicate_is_rejected(self):
        report = agent().audit(sample("duplicate"))
        self.assertEqual(report.verdict, Verdict.REJECT)
        rules = {item.rule for item in report.checks if not item.passed}
        self.assertIn("duplicate", rules)
        self.assertIn("category_limit", rules)

    def test_amount_mismatch_is_rejected(self):
        report = agent().audit(sample("amount_mismatch"))
        failed = {item.rule for item in report.checks if not item.passed}
        self.assertEqual(failed, {"amount_consistency"})

    def test_missing_number_is_rejected(self):
        report = agent().audit(sample("missing_field"))
        failed = {item.rule for item in report.checks if not item.passed}
        self.assertEqual(failed, {"required_fields"})

    def test_stale_date_needs_review(self):
        report = agent().audit(sample("stale_date"))
        self.assertEqual(report.verdict, Verdict.REVIEW)
        failed = {item.rule for item in report.checks if not item.passed}
        self.assertEqual(failed, {"issue_date"})

    def test_over_limit_is_rejected(self):
        report = agent().audit(sample("over_limit"))
        failed = {item.rule for item in report.checks if not item.passed}
        self.assertEqual(failed, {"category_limit"})

    def test_shared_engine_remembers_seen_invoices(self):
        shared = agent()
        first = shared.audit(sample("normal"))
        second = shared.audit(sample("normal"))
        self.assertEqual(first.verdict, Verdict.PASS)
        duplicate = [
            item for item in second.checks if item.rule == "duplicate"
        ][0]
        self.assertFalse(duplicate.passed)


class PolicyTests(unittest.TestCase):
    def test_limit_lookup(self):
        store = PolicyStore()
        self.assertEqual(store.limit_for("meal"), 300.0)
        self.assertEqual(store.limit_for("lodging"), 800.0)
        self.assertIsNone(store.limit_for("unknown"))

    def test_retrieve_returns_relevant_clause(self):
        inv = RegexExtractor().extract(sample("normal"))
        refs = PolicyStore().retrieve(inv, top_k=2)
        self.assertTrue(refs)
        self.assertEqual(refs[0]["clause_id"], "P-001")

    def test_markdown_report_contains_clause(self):
        text = to_markdown(agent().audit(sample("normal")))
        self.assertIn("检查明细", text)
        self.assertIn("命中制度条款", text)
        self.assertIn("P-001", text)

    def test_json_report_is_serializable(self):
        report = agent().audit(sample("normal"))
        parsed = json.loads(to_json(report))
        self.assertEqual(parsed["verdict"], "pass")
        self.assertEqual(len(parsed["checks"]), 8)


class DateResolutionTests(unittest.TestCase):
    """回归：长驻服务不能复用 RuleEngine 构造时冻结的日期。"""

    def test_run_uses_business_today_not_construction_day(self):
        class FrozenDate(date):
            @classmethod
            def today(cls):
                return cls(2020, 1, 1)

        with patch.object(rules_module, "date", FrozenDate):
            engine = rules_module.RuleEngine()
        # 兼容属性保留构造日，但 run() 不应使用它
        self.assertEqual(engine.today, date(2020, 1, 1))
        self.assertIsNone(engine.fixed_today)

        payload = dict(sample("normal"), issue_date="2026-11-20")
        invoice = RegexExtractor().extract(payload)
        with patch.object(rules_module, "business_today", return_value=date(2026, 12, 5)):
            checks = {item.rule: item for item in engine.run(invoice)}
            self.assertTrue(checks["issue_date"].passed)

        # 同一个引擎实例跨天后再次 run()，应采用新的业务日期
        with patch.object(rules_module, "business_today", return_value=date(2026, 12, 25)):
            checks2 = {item.rule: item for item in engine.run(invoice)}
            self.assertEqual(checks2["issue_date"].evidence["age_days"], 35)

    def test_business_today_uses_shanghai_timezone(self):
        self.assertEqual(rules_module.CN_TZ.utcoffset(None), rules_module.timedelta(hours=8))
        self.assertIsInstance(rules_module.business_today(), date)


if __name__ == "__main__":
    unittest.main(verbosity=2)
