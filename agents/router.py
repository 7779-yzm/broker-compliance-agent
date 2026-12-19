# -*- coding: utf-8 -*-
"""路由 Agent：入口四分类（合规咨询 / 文档审查 / 监管报送 / 无关闲聊）。

只做分流，不处理业务；四类意图的工具集、耗时与风险不同，走错链路代价高，
因此路由结果必须携带置信度与命中线索，低置信时默认进入问答并标注待确认。
"""

import re

QA_CUES = [
    "能不能", "可不可以", "可以吗", "是否", "怎么", "如何", "要求", "规定", "标准",
    "披露", "合规", "风险", "流程", "需要", "必须", "禁止", "允许", "依据", "条款",
    "多久", "多少", "谁", "什么", "？", "?",
]
REVIEW_CUES = ["审查", "审核", "检查", "帮我看看", "看一下", "风险点", "问题在哪", "材料", "文件", "招股书", "年报", "公告", "底稿"]
REPORT_CUES = ["报送", "报表", "申报", "提交交易所", "反洗钱报告", "关联交易报告", "监管报送", "填报", "导出报表"]
CHAT_CUES = ["你好", "您好", "谢谢", "感谢", "你是谁", "介绍一下你自己", "在吗", "早上好", "下午好", "辛苦了"]


def _score(text, cues):
    return sum(1 for cue in cues if cue in text)


class RouterAgent:
    node_name = "route"

    def node(self, state):
        request = state.get("request", {})
        text = (request.get("text") or "").strip()
        req_type = request.get("type")

        scores = {
            "qa": _score(text, QA_CUES) + 1,
            "review": _score(text, REVIEW_CUES) + (4 if req_type == "review" else 0),
            "report": _score(text, REPORT_CUES) + (5 if req_type == "report" else 0),
            "chat": _score(text, CHAT_CUES) + (3 if req_type == "chat" else 0),
        }
        if request.get("doc_id") or request.get("upload_id"):
            scores["review"] += 6
        if request.get("report_type"):
            scores["report"] += 6
        if text and not re.search(r"[\u4e00-\u9fa5a-zA-Z0-9]", text):
            scores["chat"] += 5

        intent = max(scores, key=scores.get)
        total = sum(scores.values()) or 1
        confidence = round(scores[intent] / total, 3)

        if intent == "chat" and len(text) > 30:
            intent = "qa"
            confidence = max(0.35, confidence - 0.2)
        if intent == "review" and not (request.get("doc_id") or request.get("upload_id")):
            # 用户口头要求审查但未指定文件：进入问答，提示选择文件
            state["route"] = {
                "intent": "qa",
                "confidence": confidence,
                "cues": [cue for cue in REVIEW_CUES if cue in text],
                "notice": "未指定待审文件，已转入合规咨询；请在“文档审查”中选择文件后再提交。",
                "short_circuit": True,
            }
            state["intent"] = "qa"
            state["answer"] = state["route"]["notice"]
            state["status"] = "completed"
            return state

        state["intent"] = intent
        state["route"] = {
            "intent": intent,
            "confidence": confidence,
            "scores": scores,
            "cues": [cue for cue in (QA_CUES + REVIEW_CUES + REPORT_CUES + CHAT_CUES) if cue in text][:6],
        }
        if intent == "chat":
            state["route"]["short_circuit"] = True
            state["answer"] = (
                "您好，我是券商合规智能体助手。我可以：\n"
                "1）回答合规咨询（法规依据 + 出处）；\n"
                "2）审查招股书、年报、宣传材料（三轨并行 + 页码定位）；\n"
                "3）生成监管报送草稿并做四项硬校验。\n"
                "请直接描述问题，或从左侧进入对应工作台。"
            )
            state["status"] = "completed"
        return state
