# -*- coding: utf-8 -*-
"""HTTP 接入层测试：健康检查、会话、SSE、审计、租户校验。"""

import json
import threading
import unittest
import urllib.error
import urllib.request

from tests import helpers
from app.server import create_server


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request(self, path, method="GET", payload=None, tenant="TENANT-A"):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json", "X-Tenant-Id": tenant},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_health(self):
        status, data = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "ok")
        self.assertIn("tenants", data)

    def test_chat_and_sessions(self):
        status, data = self.request("/api/chat", "POST", {"text": "年报必须披露哪些内容？"})
        self.assertEqual(status, 200)
        thread_id = data["view"]["thread_id"]
        self.assertTrue(data["view"]["answer"])

        status, listing = self.request("/api/sessions")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["thread_id"] == thread_id for item in listing["items"]))

        status, detail = self.request("/api/sessions/" + thread_id)
        self.assertEqual(status, 200)
        self.assertEqual(len(detail["steps"]), 4)
        self.assertEqual(detail["steps"][0]["node"], "route")

    def test_sse_stream(self):
        payload = json.dumps({"kind": "chat", "text": "客户身份识别有哪些要求？"}).encode("utf-8")
        request = urllib.request.Request(
            self.base + "/api/run/stream", data=payload, method="POST",
            headers={"Content-Type": "application/json", "X-Tenant-Id": "TENANT-A"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read().decode("utf-8")
        events = []
        for chunk in body.split("\n\n"):
            for line in chunk.split("\n"):
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))
        types = [event["type"] for event in events]
        self.assertIn("node", types)
        self.assertIn("result", types)
        self.assertGreaterEqual(len(types), 5)

    def test_tenant_forbidden(self):
        status, data = self.request("/api/chat", "POST", {"text": "测试"}, tenant="TENANT-Z")
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "TENANT_FORBIDDEN")

    def test_unknown_api(self):
        status, data = self.request("/api/not-exists")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "API_NOT_FOUND")

    def test_upload_flow(self):
        import base64
        content = "测试材料\n第 1 页：营业收入合计 1000 万元。\n第 2 页：风险因素可能产生影响。".encode("utf-8")
        status, data = self.request("/api/documents/upload", "POST", {
            "filename": "测试材料.txt",
            "content_base64": base64.b64encode(content).decode(),
        })
        self.assertEqual(status, 200)
        self.assertIn("doc_id", data)
        self.assertGreaterEqual(data["page_count"], 1)

        status, docs = self.request("/api/documents")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["doc_id"] == data["doc_id"] for item in docs["items"]))


if __name__ == "__main__":
    unittest.main()
