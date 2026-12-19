# -*- coding: utf-8 -*-
"""API 服务层：会话执行、审计查询、文档上传、报送、配置与评测。

HTTP 细节在 app/server.py；本层只处理业务编排与租户隔离，便于单测直接调用。
"""

import base64
import uuid

from agents.pipeline import NODE_CATALOG, build_graph
from app.errors import ApiError
from config import (
    APP_NAME, AUDIT_RETAIN_YEARS, BUILD, CFG, DATA_DISCLOSURE, LLM_MODEL,
    SESSION_ARCHIVE_DAYS, TENANTS, VERSION,
)
from graph.checkpointer import Checkpointer
from graph.state import add_error, new_state, public_view
from tools import documents, reports_data, retrieval
from tools.llm import get_llm


class ApiService:
    def __init__(self, repository):
        self.repo = repository
        self.checkpointer = Checkpointer(repository)
        self.graph = build_graph(repository)
        self.llm = get_llm()

    # ------------------------------------------------------------ 会话执行
    def _invoke(self, state, on_event=None, resume=False):
        try:
            state = self.graph.invoke(state, checkpointer=self.checkpointer, on_event=on_event, resume=resume)
        except Exception as exc:
            state["status"] = "failed"
            add_error(state, "api", "%s: %s" % (type(exc).__name__, exc))
            try:
                self.repo.upsert_session(
                    state["thread_id"], state["tenant_id"], state["user_id"],
                    state.get("intent"), "failed", "执行失败：%s" % exc,
                    state.get("degraded", []), {"error": str(exc)},
                )
                self.repo.add_audit(state["tenant_id"], state["thread_id"], "session.failed", {"error": str(exc)})
            except Exception:
                pass
        return state

    def _start_session(self, state):
        self.repo.upsert_session(
            state["thread_id"], state["tenant_id"], state["user_id"],
            state.get("intent"), "running", "", [], {},
        )

    def chat(self, context, payload, on_event=None):
        text = (payload.get("text") or "").strip()
        if not text:
            raise ApiError(400, "EMPTY_QUERY", "问题内容不能为空")
        if len(text) > 4000:
            raise ApiError(400, "QUERY_TOO_LONG", "问题内容超过 4000 字，请拆分后提问")
        thread_id = payload.get("thread_id")
        history = []
        resume = bool(payload.get("resume"))
        if thread_id:
            session = self.repo.get_session(thread_id, context.tenant_id)
            if not session:
                raise ApiError(404, "THREAD_NOT_FOUND", "会话不存在或不属于当前租户")
            loaded = self.checkpointer.load(thread_id)
            if loaded:
                history = loaded[0].get("history", [])
        state = new_state(
            context.tenant_id, context.user_id,
            {"type": "chat", "text": text},
            thread_id=thread_id,
        )
        state["history"] = history[-8:]
        self._start_session(state)
        return self._invoke(state, on_event=on_event, resume=resume and bool(thread_id))

    def review(self, context, payload, on_event=None):
        doc_id = payload.get("doc_id") or payload.get("upload_id")
        if not doc_id:
            raise ApiError(400, "DOC_REQUIRED", "请选择待审文件")
        doc = documents.get_doc(doc_id)
        if doc:
            title = doc["title"]
            page_count = len(doc.get("pages", []))
        else:
            upload = self.repo.get_upload(doc_id, context.tenant_id)
            if not upload:
                raise ApiError(404, "DOC_NOT_FOUND", "文件不存在或不属于当前租户")
            title = upload["title"]
            page_count = len(upload.get("pages", []))
        state = new_state(
            context.tenant_id, context.user_id,
            {"type": "review", "doc_id": doc_id, "text": "审查《%s》" % title},
        )
        state["request"]["doc_title"] = title
        state["request"]["page_count"] = page_count
        self._start_session(state)
        return self._invoke(state, on_event=on_event)

    def report(self, context, payload, on_event=None):
        report_type = payload.get("report_type")
        if not report_type:
            raise ApiError(400, "REPORT_TYPE_REQUIRED", "请选择报送类型")
        template = reports_data.get_template(report_type)
        if not template:
            raise ApiError(400, "REPORT_TYPE_UNKNOWN", "未知的报送类型：%s" % report_type)
        variant = payload.get("variant") or "normal"
        dataset = reports_data.get_dataset(context.tenant_id, report_type, variant)
        if not dataset:
            raise ApiError(404, "DATASET_NOT_FOUND", "当前租户未配置该报送类型的数据")
        state = new_state(
            context.tenant_id, context.user_id,
            {"type": "report", "report_type": report_type, "variant": variant,
             "text": "生成并报送%s" % template["name"]},
        )
        self._start_session(state)
        return self._invoke(state, on_event=on_event)

    def resume(self, context, thread_id, on_event=None):
        session = self.repo.get_session(thread_id, context.tenant_id)
        if not session:
            raise ApiError(404, "THREAD_NOT_FOUND", "会话不存在或不属于当前租户")
        loaded = self.checkpointer.load(thread_id)
        if not loaded:
            raise ApiError(409, "NO_CHECKPOINT", "该会话没有可续跑的检查点")
        state = new_state(context.tenant_id, context.user_id, {"type": "chat", "text": ""}, thread_id=thread_id)
        return self._invoke(state, on_event=on_event, resume=True)

    # ------------------------------------------------------------ 查询
    def session_detail(self, context, thread_id):
        session = self.repo.get_session(thread_id, context.tenant_id)
        if not session:
            raise ApiError(404, "THREAD_NOT_FOUND", "会话不存在或不属于当前租户")
        steps = self.checkpointer.steps(thread_id)
        digests = []
        for step in steps:
            digests.append({
                "seq": step["seq"],
                "node": step["node"],
                "status": step["status"],
                "ms": step["elapsed_ms"],
                "created_at": step["created_at"],
                "digest": self._digest(step["state"]),
            })
        final_state = steps[-1]["state"] if steps else {}
        return {
            "session": session,
            "steps": digests,
            "final": public_view(final_state) if final_state else None,
            "audits": self.repo.list_audits(context.tenant_id, thread_id=thread_id, limit=50),
        }

    def _digest(self, state):
        review = state.get("review") or {}
        report = state.get("report") or {}
        trace = state.get("trace") or []
        return {
            "intent": state.get("intent"),
            "status": state.get("status"),
            "answer": (state.get("answer") or "")[:160],
            "review": {
                "overall_score": review.get("overall_score"),
                "levels": review.get("level_distribution"),
                "gate": (review.get("gate") or {}).get("passed"),
                "gate_attempts": (review.get("gate") or {}).get("attempts"),
            } if review else None,
            "report": {
                "status": report.get("status"),
                "record_id": report.get("record_id"),
            } if report else None,
            "degraded": [item.get("code") for item in state.get("degraded", [])],
            "last_trace": trace[-1] if trace else None,
            "metrics": state.get("metrics"),
        }

    def sessions(self, context, query):
        limit = min(200, max(1, int(query.get("limit", ["50"])[0])))
        offset = max(0, int(query.get("offset", ["0"])[0]))
        intent = query.get("intent", [None])[0]
        status = query.get("status", [None])[0]
        keyword = query.get("q", [None])[0]
        return {
            "items": self.repo.list_sessions(context.tenant_id, limit, offset, intent, status, keyword),
            "total": self.repo.count_sessions(context.tenant_id),
            "retention": {"session_archive_days": SESSION_ARCHIVE_DAYS, "audit_retention_years": AUDIT_RETAIN_YEARS},
        }

    def memories(self, context, query):
        user_id = query.get("user_id", [None])[0]
        return {"items": self.repo.list_memories(context.tenant_id, user_id, limit=100)}

    def stats(self, context):
        data = self.repo.stats(context.tenant_id)
        snapshot = CFG.snapshot()
        data.update({
            "counters": snapshot["counters"],
            "storage": snapshot["storage_backend"],
            "llm_mode": snapshot["llm_mode"],
            "vector_backend": snapshot["vector_backend"],
            "gate_max_retry": snapshot["thresholds"]["gate_max_retry"],
            "retrieval_timeout": snapshot["thresholds"]["retrieval_timeout"],
        })
        return data

    def documents(self, context):
        items = documents.list_documents()
        for item in items:
            item["source"] = "builtin"
        for upload in self.repo.list_uploads(context.tenant_id):
            items.append({
                "doc_id": upload["doc_id"],
                "title": upload["title"],
                "doc_type": upload.get("doc_type", ""),
                "issuer": "",
                "period": "",
                "page_count": len(upload.get("pages", [])),
                "source": "upload",
                "created_at": upload.get("created_at"),
            })
        return {"items": items}

    def upload_document(self, context, payload):
        filename = payload.get("filename") or "uploaded.txt"
        content = payload.get("content_base64")
        if not content:
            raise ApiError(400, "CONTENT_REQUIRED", "缺少文件内容")
        try:
            raw = base64.b64decode(content.split(",")[-1])
        except Exception:
            raise ApiError(400, "CONTENT_INVALID", "文件内容不是合法的 Base64")
        if len(raw) > 20 * 1024 * 1024:
            raise ApiError(413, "FILE_TOO_LARGE", "文件超过 20MB 限制")
        try:
            doc = documents.parse_upload(filename, raw)
        except ValueError as exc:
            raise ApiError(400, "PARSE_FAILED", str(exc))
        doc_id = "UP-%s" % uuid.uuid4().hex[:12]
        doc["doc_id"] = doc_id
        self.repo.save_upload(
            doc_id, context.tenant_id, context.user_id, doc["title"], doc["doc_type"],
            doc["pages"], doc["meta"],
        )
        self.repo.add_audit(context.tenant_id, None, "document.uploaded", {
            "doc_id": doc_id, "title": doc["title"], "pages": len(doc["pages"]),
            "low_quality_pages": doc["parse_info"]["low_quality_pages"],
        })
        return {
            "doc_id": doc_id,
            "title": doc["title"],
            "page_count": len(doc["pages"]),
            "low_quality_pages": doc["parse_info"]["low_quality_pages"],
            "engine": doc["parse_info"]["engine"],
        }

    def regulations(self, context, query):
        q = (query.get("q", [""])[0] or "").strip()
        limit = min(50, max(1, int(query.get("limit", ["20"])[0])))
        status = query.get("status", [None])[0]
        if q:
            results = retrieval.search(q, top_k=limit)
            items = []
            for item in results:
                clause = dict(item["clause"])
                clause["score"] = item.get("final")
                items.append(clause)
        else:
            items = retrieval.load_regulations()
        if status:
            items = [item for item in items if item.get("status") == status]
        return {"items": items[:limit], "total": len(items), "index": retrieval.index_stats()}

    def report_options(self, context):
        return {
            "templates": reports_data.list_templates(),
            "datasets": reports_data.list_datasets(context.tenant_id),
            "recent": self.repo.list_reports(context.tenant_id, limit=20),
        }

    def reports(self, context):
        return {"items": self.repo.list_reports(context.tenant_id, limit=50)}

    # ------------------------------------------------------------ 平台信息
    def health(self):
        llm_health = self.llm.health(force=True)
        index = retrieval.index_stats()
        return {
            "status": "ok",
            "app": APP_NAME,
            "version": VERSION,
            "build": BUILD,
            "tenants": [{"id": key, "name": value["name"], "short": value["short"]} for key, value in TENANTS.items()],
            "storage": {"backend": self.repo.backend},
            "llm": llm_health,
            "retrieval": {"backend": index["backend"], "clause_count": index["clause_count"]},
            "thresholds": CFG.snapshot()["thresholds"],
            "counters": CFG.snapshot()["counters"],
            "degrade": CFG.snapshot()["degrade"],
        }

    def config(self):
        return CFG.snapshot()

    def update_config(self, payload):
        snapshot = CFG.update(payload)
        self.repo.add_audit(
            "PLATFORM", None, "config.updated",
            {key: payload.get(key) for key in ("degrade", "force_gate_fail", "max_review_retry", "local_engine_latency")},
        )
        return snapshot

    def architecture(self):
        return {
            "app": APP_NAME,
            "version": VERSION,
            "build": BUILD,
            "nodes": NODE_CATALOG,
            "agents": [
                {"name": "路由 Agent", "role": "入口四分类", "tools": ["意图打分", "置信度评估"]},
                {"name": "问答 Agent", "role": "RAG 检索增强", "tools": ["双路召回", "精排", "条款生成", "引用输出"]},
                {"name": "审查 Agent", "role": "三轨并行审查", "tools": ["规则引擎", "LLM 六维评分", "法规交叉验证", "核验门控"]},
                {"name": "报送 Agent", "role": "五步流水线", "tools": ["业务取数", "模板生成", "四项硬校验", "Excel/XML/PDF 导出"]},
            ],
            "tool_layers": [
                {"key": "rule", "name": "规则引擎", "desc": "关联交易、名单、必备要素、数据勾稽、禁用表述；确定性判定，不调用模型"},
                {"key": "llm", "name": "LLM 研判", "desc": "六维评分、宏观研判、问答生成；vLLM + Qwen2.5-7B，支持本地降级"},
                {"key": "rag", "name": "向量检索", "desc": "BM25 稀疏 + 稠密向量双路召回 + 规则精排；可按 Milvus 后端扩展"},
                {"key": "api", "name": "外部接口", "desc": "业务系统取数、交易所报送通道、文件归档"},
            ],
            "storage": [
                {"name": "会话状态", "desc": "按 thread_id 落库，逐步检查点，支撑断点续跑与审计回溯", "table": "sessions / steps"},
                {"name": "长期记忆", "desc": "tenant_id + user_id 隔离，记录意图、支路、答案、依据、置信度、降级标记", "table": "memories"},
                {"name": "报送记录", "desc": "校验结果与导出文件全量归档", "table": "reports"},
                {"name": "审计留痕", "desc": "会话级操作与降级事件，按租户与会话可查", "table": "audits"},
            ],
            "degradation": [
                {"component": "法规检索", "rule": "超时 %.0fs → FAQ 缓存" % CFG.retrieval_timeout, "code": "RETRIEVAL_TIMEOUT"},
                {"component": "vLLM 推理", "rule": "连续 3 次健康检查失败 → 摘除实例；调用失败 → 本地抽取/模板兜底", "code": "LLM_FALLBACK"},
                {"component": "审查单轨", "rule": "失败 → 中性 50 分 + 建议人工复核，其余轨道继续", "code": "TRACK_X_FAILED"},
                {"component": "核验门控", "rule": "不通过 → 回退重审，最多 %d 次；仍失败则标注人工复核" % CFG.max_review_retry, "code": "GATE_OVERRIDE"},
            ],
            "retention": {
                "session_archive_days": SESSION_ARCHIVE_DAYS,
                "audit_retention_years": AUDIT_RETAIN_YEARS,
                "law_versioned": True,
            },
            "data_sources": DATA_DISCLOSURE,
            "adapters": [
                {"component": "编排层", "current": "StateGraph 执行器（LangGraph 同构语义）", "production": "langgraph StateGraph + PostgreSQL Checkpointer"},
                {"component": "推理层", "current": "vLLM OpenAI 兼容客户端 / 本地确定性引擎", "production": "vLLM + Qwen2.5-7B-Instruct（多实例健康检查）"},
                {"component": "检索层", "current": "BM25 + 哈希稠密向量 + 规则精排", "production": "Milvus + BGE-M3 + BGE-Reranker"},
                {"component": "存储层", "current": "SQLite（表结构与 PG 同构）", "production": "PostgreSQL（COMPLIANCE_PG_DSN）"},
                {"component": "缓存层", "current": "data/faq.json", "production": "Redis FAQ 缓存 + 限流"},
                {"component": "接入层", "current": "标准库 ThreadingHTTPServer", "production": "FastAPI + Uvicorn / 网关"},
            ],
            "llm": {"mode": CFG.llm_mode, "model": LLM_MODEL},
            "storage_backend": self.repo.backend,
        }

    # ------------------------------------------------------------ 评测
    def eval_result(self):
        from evaluation.runner import load_result
        return load_result()

    def run_eval(self, context, payload):
        from evaluation.runner import run_evaluation
        result = run_evaluation(seed=int(payload.get("seed", 42)))
        self.repo.add_audit(context.tenant_id, None, "evaluation.run", {
            "dataset_size": result["review"]["dataset_size"],
            "recall": result["review"]["recall"],
            "retrieval_hit_rate": result["retrieval"]["hit_rate"],
        })
        return result
