# -*- coding: utf-8 -*-
"""HTTP 接入层：路由、鉴权、限流、SSE 流式事件、静态资源与文件下载。

使用标准库 ThreadingHTTPServer，零外部依赖启动；生产可平移到 FastAPI，
路由与业务逻辑都已在 app/api.py 中解耦。
"""

import json
import mimetypes
import os
import queue
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agents.pipeline import NODE_CATALOG
from app.api import ApiService
from app.errors import ApiError
from app.security import LIMITER, resolve_context
from config import (
    APP_NAME, AUDIT_RETAIN_YEARS, HOST, OUTPUT_DIR, PORT, SESSION_ARCHIVE_DAYS,
    VERSION, WEB_DIR,
)
from graph.state import public_view
from storage.repository import Repository

STATIC_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

MAX_BODY = 25 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "ComplianceAgent/%s" % VERSION
    protocol_version = "HTTP/1.1"
    service = None

    # ------------------------------------------------------------ 基础设施
    def log_message(self, fmt, *args):
        # 仅记录错误级别信息，避免刷屏
        if str(args[0] if args else "").startswith(("4", "5")):
            super().log_message(fmt, *args)

    def _client_ip(self):
        forwarded = self.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return self.client_address[0]

    def _context(self, query):
        return resolve_context(self.headers, query, self._client_ip())

    def _read_json(self):
        length = int(self.headers.get("content-length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ApiError(413, "BODY_TOO_LARGE", "请求体超过 25MB 限制")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "INVALID_JSON", "请求体必须是合法 JSON")

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, download=False):
        if not os.path.isfile(path):
            raise ApiError(404, "FILE_NOT_FOUND", "文件不存在")
        size = os.path.getsize(path)
        ext = os.path.splitext(path)[1].lower()
        mime = STATIC_MIME.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store" if ext in (".html", ".js", ".css") else "private, max-age=3600")
        if download:
            name = os.path.basename(path)
            quoted = urllib.parse.quote(name)
            self.send_header("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (name.encode("ascii", "ignore").decode() or "report", quoted))
        self.end_headers()
        with open(path, "rb") as fp:
            self.wfile.write(fp.read())

    def _safe_static(self, rel_path, base):
        rel_path = rel_path.lstrip("/")
        target = os.path.normpath(os.path.join(base, rel_path))
        if not target.startswith(os.path.abspath(base)):
            raise ApiError(403, "FORBIDDEN", "非法路径")
        return target

    # ------------------------------------------------------------ HTTP 方法
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/" or path == "/index.html":
                return self._send_file(os.path.join(WEB_DIR, "index.html"))
            if path.startswith("/assets/"):
                return self._send_file(self._safe_static(path[len("/assets/"):], WEB_DIR))
            if path.startswith("/output/"):
                return self._send_file(self._safe_static(path[len("/output/"):], OUTPUT_DIR), download=query.get("download", ["0"])[0] == "1")
            if path.startswith("/api/"):
                return self._dispatch_api(method, path, query)
            return self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "资源不存在"}})
        except ApiError as exc:
            return self._send_json(exc.status, exc.to_dict())
        except BrokenPipeError:
            return
        except Exception as exc:
            traceback.print_exc()
            return self._send_json(500, {"error": {"code": "INTERNAL_ERROR", "message": str(exc)}})

    # ------------------------------------------------------------ API 路由
    def _dispatch_api(self, method, path, query):
        service = self.service
        context = self._context(query)

        if path == "/api/health" and method == "GET":
            return self._send_json(200, service.health())
        if path == "/api/architecture" and method == "GET":
            return self._send_json(200, service.architecture())
        if path == "/api/config":
            if method == "GET":
                return self._send_json(200, service.config())
            if method == "POST":
                payload = self._read_json()
                return self._send_json(200, service.update_config(payload))

        if method == "POST":
            LIMITER.check(self._client_ip())

        if path == "/api/chat" and method == "POST":
            payload = self._read_json()
            state = service.chat(context, payload)
            return self._send_json(200, {"view": public_view(state), "summary": state.get("summary")})
        if path == "/api/review" and method == "POST":
            payload = self._read_json()
            state = service.review(context, payload)
            return self._send_json(200, {"view": public_view(state), "summary": state.get("summary")})
        if path == "/api/report" and method == "POST":
            payload = self._read_json()
            state = service.report(context, payload)
            return self._send_json(200, {"view": public_view(state), "summary": state.get("summary")})
        if path == "/api/run/stream" and method == "POST":
            return self._stream(self._read_json(), context)
        if path == "/api/documents/upload" and method == "POST":
            payload = self._read_json()
            return self._send_json(200, service.upload_document(context, payload))
        if path == "/api/sessions" and method == "GET":
            return self._send_json(200, service.sessions(context, query))
        if path == "/api/memories" and method == "GET":
            return self._send_json(200, service.memories(context, query))
        if path.startswith("/api/sessions/") and path.endswith("/resume") and method == "POST":
            thread_id = path[len("/api/sessions/"):-len("/resume")]
            state = service.resume(context, thread_id)
            return self._send_json(200, {"view": public_view(state), "summary": state.get("summary")})
        if path.startswith("/api/sessions/") and method == "GET":
            thread_id = path[len("/api/sessions/"):]
            return self._send_json(200, service.session_detail(context, thread_id))
        if path == "/api/documents" and method == "GET":
            return self._send_json(200, service.documents(context))
        if path == "/api/regulations" and method == "GET":
            return self._send_json(200, service.regulations(context, query))
        if path == "/api/stats" and method == "GET":
            return self._send_json(200, service.stats(context))
        if path == "/api/audits" and method == "GET":
            thread_id = query.get("thread_id", [None])[0]
            return self._send_json(200, {"items": service.repo.list_audits(context.tenant_id, thread_id=thread_id, limit=100)})
        if path == "/api/report-options" and method == "GET":
            return self._send_json(200, service.report_options(context))
        if path == "/api/reports" and method == "GET":
            return self._send_json(200, service.reports(context))
        if path == "/api/eval" and method == "GET":
            return self._send_json(200, service.eval_result())
        if path == "/api/eval/run" and method == "POST":
            payload = self._read_json()
            return self._send_json(200, service.run_eval(context, payload))
        raise ApiError(404, "API_NOT_FOUND", "接口不存在：%s" % path)

    # ------------------------------------------------------------ SSE
    def _stream(self, payload, context):
        kind = payload.get("kind")
        service = self.service
        events = queue.Queue()

        def on_event(event):
            events.put(event)

        def worker():
            try:
                if kind == "review":
                    state = service.review(context, payload, on_event=on_event)
                elif kind == "report":
                    state = service.report(context, payload, on_event=on_event)
                else:
                    state = service.chat(context, payload, on_event=on_event)
                events.put({"type": "result", "view": public_view(state), "summary": state.get("summary")})
            except ApiError as exc:
                events.put({"type": "error", "error": exc.to_dict()["error"]})
            except Exception as exc:
                traceback.print_exc()
                events.put({"type": "error", "error": {"code": "INTERNAL_ERROR", "message": str(exc)}})
            finally:
                events.put(None)

        threading.Thread(target=worker, daemon=True).start()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                event = events.get()
                if event is None:
                    break
                chunk = "data: %s\n\n" % json.dumps(event, ensure_ascii=False, default=str)
                self.wfile.write(chunk.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return


def create_server(port=None):
    repository = Repository()
    repository.archive_expired_sessions(SESSION_ARCHIVE_DAYS)
    repository.purge_expired_audits(AUDIT_RETAIN_YEARS)
    Handler.service = ApiService(repository)
    server = ThreadingHTTPServer((HOST, port or PORT), Handler)
    server.daemon_threads = True
    return server


def main():
    server = create_server()
    print("%s v%s 已启动：http://%s:%d" % (APP_NAME, VERSION, HOST, server.server_address[1]))
    print("节点：%s" % " → ".join(node["key"] for node in NODE_CATALOG))
    print("按 Ctrl+C 停止服务")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止服务……")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
