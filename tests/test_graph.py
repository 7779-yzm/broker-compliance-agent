# -*- coding: utf-8 -*-
"""状态图与 Agent 链路测试。"""

import unittest

from tests import helpers
from app.api import ApiService
from config import CFG
from storage.repository import Repository


class GraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = Repository()
        cls.service = ApiService(cls.repo)
        cls.ctx = helpers.context()

    def tearDown(self):
        CFG.update({"degrade": {"retrieval": False, "llm": False, "track": ""}, "force_gate_fail": False})

    def test_qa_flow(self):
        state = self.service.chat(self.ctx, {"text": "宣传材料里写“稳赚不赔”可以吗？"})
        self.assertEqual(state["intent"], "qa")
        self.assertEqual(state["status"], "completed")
        self.assertTrue(state["answer"])
        self.assertTrue(state["citations"])
        nodes = [item["node"] for item in state["trace"]]
        self.assertEqual(nodes, ["route", "qa_retrieve", "qa_generate", "finalize"])
        self.assertEqual(state["trace"][-1]["status"], "ok")

    def test_review_gate_retry(self):
        state = self.service.review(self.ctx, {"doc_id": "DOC-PROSPECT-001"})
        review = state["review"]
        self.assertEqual(state["intent"], "review")
        self.assertEqual(state["retries"], 1)
        self.assertTrue(review["gate"]["passed"])
        self.assertEqual(review["gate"]["attempts"], 2)
        self.assertGreaterEqual(len(review["diagnoses"]), 4)
        for diagnosis in review["diagnoses"]:
            for basis in diagnosis["basis"]:
                self.assertEqual(basis["status"], "现行有效")
        self.assertIn("GATE_RETRY", [item["code"] for item in state["degraded"]])
        self.assertTrue(any(item.get("resolution") for item in review["diagnoses"]))

    def test_track_failure_neutral_score(self):
        CFG.update({"degrade": {"track": "B"}})
        state = self.service.review(self.ctx, {"doc_id": "DOC-ANNUAL-003"})
        tracks = {item["track"]: item for item in state["review"]["tracks"]}
        self.assertFalse(tracks["B"]["ok"])
        self.assertEqual(tracks["B"]["score"], 50)
        self.assertIn("TRACK_B_FAILED", [item["code"] for item in state["degraded"]])
        self.assertTrue(tracks["A"]["ok"] and tracks["C"]["ok"])

    def test_force_gate_fail_loop(self):
        CFG.update({"force_gate_fail": True})
        state = self.service.review(self.ctx, {"doc_id": "DOC-PROMO-004"})
        self.assertEqual(state["review"]["gate"]["attempts"], 2)
        self.assertTrue(state["review"]["gate"]["passed"])

    def test_multi_turn_memory(self):
        first = self.service.chat(self.ctx, {"text": "关联交易披露标准是多少？"})
        thread_id = first["thread_id"]
        second = self.service.chat(self.ctx, {"text": "那需要提交股东会吗？", "thread_id": thread_id})
        self.assertEqual(second["thread_id"], thread_id)
        self.assertGreaterEqual(len(second["history"]), 4)
        memories = self.repo.list_memories("TENANT-A", "tester", limit=10)
        self.assertGreaterEqual(len(memories), 2)
        self.assertTrue(all(item["thread_id"] == thread_id for item in memories[:2]))

    def test_tenant_isolation(self):
        from app.errors import ApiError
        other = helpers.context("TENANT-B")
        state = self.service.chat(other, {"text": "客户身份识别有哪些要求？"})
        sessions = self.repo.list_sessions("TENANT-B", limit=20)
        self.assertTrue(all(item["tenant_id"] == "TENANT-B" for item in sessions))
        self.assertTrue(any(item["thread_id"] == state["thread_id"] for item in sessions))
        with self.assertRaises(ApiError):
            self.service.session_detail(self.ctx, state["thread_id"])

    def test_resume_from_checkpoint(self):
        state = self.service.chat(self.ctx, {"text": "内幕信息知情人怎么管理？"})
        resumed = self.service.resume(self.ctx, state["thread_id"])
        self.assertEqual(resumed["thread_id"], state["thread_id"])
        self.assertEqual(resumed["status"], "completed")


if __name__ == "__main__":
    unittest.main()
