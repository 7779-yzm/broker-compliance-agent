# -*- coding: utf-8 -*-
"""检索层测试：召回、降级、FAQ 兜底。"""

import unittest

from tests import helpers
from config import CFG
from tools import retrieval


class RetrievalTest(unittest.TestCase):
    def tearDown(self):
        CFG.update({"degrade": {"retrieval": False}})

    def test_promise_return_query(self):
        results = retrieval.search("宣传材料写稳赚不赔可以吗")
        ids = [item["clause"]["reg_id"] for item in results]
        self.assertIn("CSRC-PROPER-2017-022", ids)
        self.assertEqual(results[0]["clause"]["status"], "现行有效")
        self.assertGreater(results[0]["final"], 0)

    def test_clause_number_rerank(self):
        results = retrieval.search("第 6.3.7 条 关联交易 3000 万元")
        self.assertEqual(results[0]["clause"]["reg_id"], "SSE-LIST-2026-0637")

    def test_no_result_for_irrelevant_query(self):
        results = retrieval.search("今天天气怎么样")
        self.assertLessEqual(len(results), 3)

    def test_timeout_degrade(self):
        CFG.update({"degrade": {"retrieval": True}})
        CFG.retrieval_timeout = 0.05
        with self.assertRaises(retrieval.RetrievalTimeout):
            retrieval.search("关联交易")
        CFG.retrieval_timeout = 3.0

    def test_faq_fallback(self):
        items = retrieval.search_faq("稳赚不赔的宣传语能写吗")
        self.assertTrue(items)
        self.assertIn("CSRC-PROPER-2017-022", items[0]["reg_ids"])


if __name__ == "__main__":
    unittest.main()
