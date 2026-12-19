# -*- coding: utf-8 -*-
"""规则引擎与两道闸门测试。"""

import unittest

from tests import helpers
from tools import documents, reports_data, rules, retrieval


class RulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prospect = documents.get_doc("DOC-PROSPECT-001")
        cls.annual = documents.get_doc("DOC-ANNUAL-002")
        cls.promo = documents.get_doc("DOC-PROMO-004")

    def test_prospect_rules(self):
        findings = rules.scan_document_rules(self.prospect, documents.parse_document(self.prospect))
        types = {item["type"] for item in findings}
        self.assertIn("关联交易审议与披露程序缺失", types)
        self.assertIn("交易对手命中反洗钱监控名单", types)
        self.assertIn("财务数据勾稽不一致", types)
        related = next(item for item in findings if item["type"] == "关联交易审议与披露程序缺失")
        self.assertEqual(related["page"], 6)
        self.assertEqual(related["level"], "High")
        self.assertTrue(related["basis"])

    def test_promo_forbidden_words(self):
        findings = rules.scan_document_rules(self.promo, documents.parse_document(self.promo))
        types = {item["type"] for item in findings}
        self.assertIn("宣传推介材料违规表述", types)
        promo = next(item for item in findings if item["type"] == "宣传推介材料违规表述")
        self.assertEqual(promo["page"], 3)

    def test_cross_validation(self):
        findings = rules.cross_validate_citations(self.annual)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["basis"][0]["status"], "已废止")
        self.assertEqual(findings[0]["replace_with"], "LAW-SEC-2019-0078")

    def test_verify_diagnosis_rejects_obsolete_basis(self):
        obsolete = [{
            "diagnosis_id": "D-01",
            "type": "引用非现行有效法规条款",
            "level": "High",
            "page": 3,
            "basis": rules._basis(["LAW-SEC-2014-0063"]),
            "suggestion": "更新引用",
            "scope": "全文",
        }]
        result = rules.verify_diagnosis(obsolete, documents.parse_document(self.annual))
        self.assertFalse(result["passed"])
        self.assertIn("非现行有效", result["failures"][0]["reason"])

    def test_verify_diagnosis_rejects_bad_page(self):
        broken = [{
            "diagnosis_id": "D-02",
            "type": "数据勾稽",
            "level": "High",
            "page": 99,
            "basis": rules._basis(["LAW-SEC-2019-0078"]),
            "suggestion": "更正",
            "scope": "财务数据",
        }]
        result = rules.verify_diagnosis(broken, documents.parse_document(self.prospect))
        self.assertFalse(result["passed"])

    def test_report_checks(self):
        template = reports_data.get_template("related_party")
        good = reports_data.get_dataset("TENANT-A", "related_party", "normal")
        bad = reports_data.get_dataset("TENANT-A", "related_party", "faulty")
        ok = rules.check_report(template, good["fields"], good["details"])
        self.assertTrue(ok["passed"])
        failed = rules.check_report(template, bad["fields"], bad["details"])
        self.assertFalse(failed["passed"])
        failed_names = {item["name"] for item in failed["checks"] if not item["passed"]}
        self.assertEqual(failed_names, {"必填字段完整性", "数值合理区间", "明细合计等于汇总", "法规格式匹配"})

    def test_regulation_versions(self):
        mapping = retrieval.regs_map()
        self.assertEqual(mapping["LAW-SEC-2014-0063"]["status"], "已废止")
        self.assertEqual(mapping["LAW-SEC-2014-0063"]["replaced_by"], "LAW-SEC-2019-0078")
        self.assertEqual(mapping["SSE-LIST-2026-0637"]["status"], "现行有效")


if __name__ == "__main__":
    unittest.main()
