# -*- coding: utf-8 -*-
"""8 节点状态图装配与收口节点（最终落库、长期记忆、审计）。

节点清单（与项目资料一致）：
  1 route           入口路由（四分类）
  2 qa_retrieve     问答 · 法规库双路召回 + 精排
  3 qa_generate     问答 · 依据条款生成
  4 review_scan     审查 · 解析 + 三轨并行
  5 review_merge    审查 · 三轨汇合 + CoT 五元组诊断
  6 review_gate     审查 · 规则核验门控（回退闭环）
  7 report_pipeline 报送 · 五步流水线
  8 finalize        结束 · 记忆写入与审计留痕
"""

from config import SESSION_ARCHIVE_DAYS, TENANTS
from agents.qa import QAAgent
from agents.report import ReportAgent
from agents.review import ReviewAgent
from agents.router import RouterAgent
from graph.engine import StateGraph
from graph.state import add_degrade


NODE_CATALOG = [
    {"key": "route", "name": "入口路由", "group": "路由 Agent", "desc": "四分类：合规咨询 / 文档审查 / 监管报送 / 闲聊"},
    {"key": "qa_retrieve", "name": "法规检索", "group": "问答 Agent", "desc": "BM25 稀疏 + 稠密向量双路召回，规则精排"},
    {"key": "qa_generate", "name": "答案生成", "group": "问答 Agent", "desc": "仅依据召回条款生成，输出出处与置信度"},
    {"key": "review_scan", "name": "解析与三轨", "group": "审查 Agent", "desc": "页级解析；规则 / LLM 评分 / 法规交叉验证并行"},
    {"key": "review_merge", "name": "汇合研判", "group": "审查 Agent", "desc": "CoT 研判，输出五元组诊断并定位页码"},
    {"key": "review_gate", "name": "核验门控", "group": "审查 Agent", "desc": "依据可核验 + 条款现行有效；不通过回退重审"},
    {"key": "report_pipeline", "name": "报送流水线", "group": "报送 Agent", "desc": "取数 / 生成 / 四项硬校验 / 导出 / 留痕"},
    {"key": "finalize", "name": "收口与审计", "group": "平台", "desc": "长期记忆写入、会话归档、审计事件"},
]


def _summary(state):
    intent = state.get("intent")
    if intent == "qa":
        answer = (state.get("answer") or "").strip().replace("\n", " ")
        return "咨询：" + (answer[:80] + "……" if len(answer) > 80 else answer)
    if intent == "review":
        review = state.get("review", {})
        diagnoses = review.get("diagnoses", [])
        levels = review.get("level_distribution", {})
        return "审查《%s》：%s 分，%d 条诊断（高 %s / 中 %s / 低 %s），核验 %s" % (
            review.get("doc", {}).get("title", ""), review.get("overall_score", "-"), len(diagnoses),
            levels.get("High", 0), levels.get("Medium", 0), levels.get("Low", 0),
            "通过" if review.get("gate", {}).get("passed") else "未通过",
        )
    if intent == "report":
        report = state.get("report", {})
        report_name = (report.get("template") or {}).get("name") or report.get("report_type") or "报送"
        status = report.get("status", state.get("status"))
        label = {"exported": "已导出", "halted": "校验中断退回", "export_failed": "导出失败"}.get(status, status)
        return "报送 %s：%s" % (report_name, label)
    return (state.get("answer") or "会话结束").strip()[:120]


def make_finalize(repository):
    def finalize(state):
        intent = state.get("intent")
        if state.get("status") == "running":
            state["status"] = "completed"
        state["summary"] = _summary(state)
        tenant_id = state["tenant_id"]
        review = state.get("review", {})
        report = state.get("report", {})

        meta = {
            "review_ms": state.get("metrics", {}).get("review_ms"),
            "gate": state.get("metrics", {}).get("gate"),
            "report_status": report.get("status"),
            "artifacts": [a.get("file") for a in report.get("artifacts", [])],
            "retries": state.get("retries", 0),
            "node_count": len(state.get("trace", [])),
        }
        meta = {key: value for key, value in meta.items() if value is not None}

        question = (state.get("request", {}).get("text") or "").strip()
        answer = state.get("answer") or state.get("summary") or ""
        citations = state.get("citations") or []
        confidence = state.get("confidence")
        if intent in ("qa", "review", "report"):
            self_confidence = confidence
            if intent == "review":
                self_confidence = review.get("overall_score")
            try:
                repository.save_memory(
                    tenant_id, state["user_id"], state["thread_id"], intent,
                    state.get("route", {}).get("intent", intent),
                    question, answer, citations, self_confidence or 0,
                    state.get("degraded", []),
                )
            except Exception as exc:
                add_degrade(state, "MEMORY_WRITE_FAILED", "长期记忆写入失败：%s" % exc)

        try:
            repository.upsert_session(
                state["thread_id"], tenant_id, state["user_id"], intent, state["status"],
                state.get("summary", ""), state.get("degraded", []), meta,
            )
            repository.add_audit(tenant_id, state["thread_id"], "session." + state["status"], {
                "intent": intent,
                "summary": state.get("summary", ""),
                "degraded": [item.get("code") for item in state.get("degraded", [])],
                "metrics": state.get("metrics", {}),
                "trace": state.get("trace", []),
            })
        except Exception as exc:
            add_degrade(state, "AUDIT_WRITE_FAILED", "审计落库失败：%s" % exc)

        state["metrics"]["retention"] = {
            "session_archive_days": SESSION_ARCHIVE_DAYS,
            "audit_retention": "按券商合规要求保留 5 年",
        }
        return state

    return finalize


def build_graph(repository):
    router = RouterAgent()
    qa = QAAgent()
    reviewer = ReviewAgent(repository)
    reporter = ReportAgent(repository)
    finalize = make_finalize(repository)

    graph = StateGraph("compliance-agent-platform", max_steps=40)
    graph.add_node("route", router.node)
    graph.add_node("qa_retrieve", qa.node_retrieve)
    graph.add_node("qa_generate", qa.node_generate)
    graph.add_node("review_scan", reviewer.node_scan)
    graph.add_node("review_merge", reviewer.node_merge)
    graph.add_node("review_gate", reviewer.node_gate)
    graph.add_node("report_pipeline", reporter.node_pipeline)
    graph.add_node("finalize", finalize)

    graph.add_conditional_edges("route", lambda state: (
        "finalize" if state.get("route", {}).get("short_circuit")
        else {"qa": "qa_retrieve", "review": "review_scan", "report": "report_pipeline"}.get(state.get("intent"), "finalize")
    ))
    graph.add_conditional_edges("qa_retrieve", lambda state: "qa_generate")
    graph.add_conditional_edges("qa_generate", lambda state: "finalize")
    graph.add_conditional_edges("review_scan", lambda state: "review_merge")
    graph.add_conditional_edges("review_merge", lambda state: "review_gate")
    graph.add_conditional_edges("review_gate", lambda state: "review_scan" if state.get("need_rework") else "finalize")
    graph.add_conditional_edges("report_pipeline", lambda state: "finalize")
    graph.set_entry("route").compile()
    return graph


def tenant_name(tenant_id):
    return TENANTS.get(tenant_id, {}).get("name", tenant_id)
