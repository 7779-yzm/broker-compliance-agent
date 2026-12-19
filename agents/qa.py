# -*- coding: utf-8 -*-
"""问答 Agent：问题理解 → 法规库双路召回 + 精排 → 依据条款生成 → 引用与置信度。

降级契约：
  - 检索超时/异常 → FAQ 缓存兜底，答案带 RETRIEVAL_TIMEOUT 降级标记
  - vLLM 不可用 → 抽取式答案兜底，带 LLM_FALLBACK 标记
  - 无检索结果 → 明确告知无依据，不编造
"""

from graph.state import add_degrade, append_history
from tools import retrieval
from tools.llm import LLMUnavailable, get_llm


def _citation(clause, score=None):
    return {
        "reg_id": clause["reg_id"],
        "doc_title": clause["doc_title"],
        "clause_no": clause["clause_no"],
        "status": clause["status"],
        "version": clause.get("version", ""),
        "score": score,
        "source_url": clause.get("source_url", ""),
    }


class QAAgent:
    def __init__(self):
        self.llm = get_llm()

    def _build_query(self, state):
        query = (state.get("request", {}).get("text") or "").strip()
        history = state.get("history") or []
        if len(query) <= 8 and history:
            # 追问场景：拼接上一轮问题，避免指代丢失
            for item in reversed(history):
                if item.get("role") == "user" and item.get("content"):
                    query = "%s %s" % (item["content"], query)
                    break
        return query

    def node_retrieve(self, state):
        query = self._build_query(state)
        state["metrics"]["query"] = query
        state.pop("qa_fallback", None)
        try:
            results = retrieval.search(query)
            state["retrieved"] = [
                {
                    **_citation(item["clause"], item.get("final")),
                    "final": item.get("final"),
                    "channels": item.get("channels"),
                    "snippet": item.get("snippet"),
                    "backend": item.get("backend"),
                }
                for item in results
            ]
            state["metrics"]["retrieval_ms"] = retrieval.last_elapsed_ms()
            if not results:
                add_degrade(state, "NO_EVIDENCE", "法规库未召回相关条款，答案不包含法规依据，请人工确认")
        except retrieval.RetrievalTimeout as exc:
            self._fallback(state, query, "RETRIEVAL_TIMEOUT", str(exc))
        except Exception as exc:
            self._fallback(state, query, "RETRIEVAL_ERROR", "法规库检索异常：%s" % exc)
        return state

    def _fallback(self, state, query, code, message):
        faq_items = retrieval.search_faq(query)
        state["retrieved"] = []
        state["qa_fallback"] = {"mode": "faq", "items": faq_items}
        add_degrade(state, code, "%s；已降级为 FAQ 缓存答案（可能不完整，需人工复核）" % message)
        state["metrics"]["retrieval_ms"] = retrieval.last_elapsed_ms()

    def node_generate(self, state):
        query = state["metrics"].get("query") or state.get("request", {}).get("text", "")
        clauses = [
            retrieval.find_clause_by_id(item["reg_id"])
            for item in state.get("retrieved", [])
            if retrieval.find_clause_by_id(item["reg_id"])
        ]

        fallback = state.get("qa_fallback")
        if fallback and fallback.get("items"):
            answer = self._faq_answer(fallback["items"])
            citations = []
            for item in fallback["items"]:
                for reg_id in item.get("reg_ids", []):
                    clause = retrieval.find_clause_by_id(reg_id)
                    if clause and all(c["reg_id"] != clause["reg_id"] for c in citations):
                        citations.append(_citation(clause, None))
            state["answer"] = answer
            state["citations"] = citations
            state["confidence"] = 0.55
            append_history(state, "user", query)
            append_history(state, "assistant", answer)
            state["metrics"]["qa_engine"] = "faq-cache"
            return state

        if not clauses:
            answer = (
                "未在现行有效法规库中检索到与该问题直接对应的条款，无法给出有依据的结论。\n"
                "建议：补充业务场景与产品类型后重试，或提交合规部门人工确认；在获得依据前不应对外答复。"
            )
            state["answer"] = answer
            state["citations"] = []
            state["confidence"] = 0.3
            add_degrade(state, "NO_EVIDENCE", "无召回结果，已按“不编造”策略返回")
            append_history(state, "user", query)
            append_history(state, "assistant", answer)
            state["metrics"]["qa_engine"] = "none"
            return state

        history = state.get("history") or []
        try:
            result = self.llm.generate_answer(query, clauses, history)
            engine = result.get("engine", "local")
            answer = result["answer"]
        except LLMUnavailable as exc:
            engine = "local"
            answer = self.llm._local_answer(query, clauses)
            add_degrade(state, "LLM_FALLBACK", "vLLM 推理不可用（%s），已切换为本地抽取式答案" % exc)
        if engine != "vllm" and state.get("route", {}).get("intent") == "qa" and self.llm.mode == "vllm":
            add_degrade(state, "LLM_FALLBACK", "vLLM 未返回有效结果，已切换为本地抽取式答案")

        citations = [_citation(clause, state["retrieved"][idx].get("final")) for idx, clause in enumerate(clauses)]
        state["answer"] = answer
        state["citations"] = citations if engine == "vllm" else citations[:3]
        top_scores = [item.get("final") or 0 for item in state.get("retrieved", [])[:3]]
        basis = sum(top_scores) / len(top_scores) if top_scores else 0.0
        state["confidence"] = round(min(0.96, 0.45 + 0.5 * basis), 2)
        state["metrics"]["qa_engine"] = engine
        if "qa_ms" not in state["metrics"]:
            state["metrics"]["qa_ms"] = 0
        append_history(state, "user", query)
        append_history(state, "assistant", answer)
        return state

    def _faq_answer(self, items):
        parts = ["（当前为降级答案：法规库检索不可用，以下取自常见问题缓存）"]
        citations = []
        for idx, item in enumerate(items, start=1):
            parts.append("%d. %s\n%s" % (idx, item["question"], item["answer"]))
            for reg_id in item.get("reg_ids", []):
                clause = retrieval.find_clause_by_id(reg_id)
                if clause:
                    citations.append("%s%s" % (clause["doc_title"], clause["clause_no"]))
        if citations:
            parts.append("依据：%s" % "、".join(dict.fromkeys(citations)))
        return "\n\n".join(parts)
