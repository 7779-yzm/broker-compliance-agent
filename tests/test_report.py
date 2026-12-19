# -*- coding: utf-8 -*-
"""报送流水线与导出文件测试。"""

import os
import unittest

from tests import helpers
from app.api import ApiService
from storage.repository import Repository


class ReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = Repository()
        cls.service = ApiService(cls.repo)
        cls.ctx = helpers.context()

    def test_normal_report_exports(self):
        state = self.service.report(self.ctx, {"report_type": "related_party", "variant": "normal"})
        report = state["report"]
        self.assertEqual(report["status"], "exported")
        self.assertTrue(report["checks"]["passed"])
        self.assertEqual(len(report["artifacts"]), 3)
        for artifact in report["artifacts"]:
            self.assertTrue(os.path.exists(artifact["path"]))
            self.assertGreater(artifact["size"], 0)
        self.assertIsNotNone(report.get("record_id"))

    def test_pdf_contains_chinese(self):
        state = self.service.report(self.ctx, {"report_type": "related_party", "variant": "normal"})
        pdf = next(item for item in state["report"]["artifacts"] if item["type"] == "pdf")
        try:
            import pymupdf
        except ImportError:
            self.skipTest("未安装 PyMuPDF")
        document = pymupdf.open(pdf["path"])
        text = "".join(page.get_text() for page in document)
        document.close()
        self.assertIn("关联交易", text)
        self.assertIn("四项", text)

    def test_xlsx_readable(self):
        state = self.service.report(self.ctx, {"report_type": "aml", "variant": "normal"})
        artifact = next(item for item in state["report"]["artifacts"] if item["type"] == "xlsx")
        try:
            from openpyxl import load_workbook
        except ImportError:
            self.skipTest("未安装 openpyxl")
        workbook = load_workbook(artifact["path"])
        sheet = workbook.active
        values = [str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value]
        self.assertTrue(any("机构名称" in value for value in values))

    def test_faulty_report_halts(self):
        state = self.service.report(self.ctx, {"report_type": "related_party", "variant": "faulty"})
        report = state["report"]
        self.assertEqual(state["status"], "halted")
        self.assertEqual(report["status"], "halted")
        self.assertFalse(report["checks"]["passed"])
        self.assertEqual(report.get("artifacts", []), [])
        codes = [item["code"] for item in state["degraded"]]
        self.assertIn("REPORT_CHECK_FAILED", codes)
        step_names = [step["name"] for step in report["steps"]]
        self.assertIn("多格式导出", step_names)

    def test_tenant_isolation_on_report(self):
        from app.errors import ApiError
        other = helpers.context("TENANT-C")
        with self.assertRaises(ApiError) as raised:
            self.service.report(other, {"report_type": "related_party", "variant": "normal"})
        self.assertEqual(raised.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
