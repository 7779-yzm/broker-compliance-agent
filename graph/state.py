# -*- coding: utf-8 -*-
"""共享状态定义与校验。

一次请求 = 一个 thread；状态字典在 8 个节点间流转，每一步由 Checkpointer 落库，
用于断点续跑、多轮会话与审计回溯。状态按 thread_id 隔离，业务数据按 tenant_id 隔离。
"""

import time
import uuid

REQUIRED_KEYS = (
    "thread_id", "tenant_id", "user_id", "request", "intent", "route",
    "retrieved", "answer", "citations", "review", "report",
    "degraded", "errors", "trace", "status", "retries",
)


class StateValidationError(ValueError):
    pass


def new_thread_id(prefix="TH"):
    return "%s-%s-%s" % (prefix, time.strftime("%Y%m%d%H%M%S"), uuid.uuid4().hex[:8])


def new_state(tenant_id, user_id, request, thread_id=None):
    state = {
        "thread_id": thread_id or new_thread_id(),
        "tenant_id": tenant_id,
        "user_id": user_id,
        "request": request,
        "history": [],
        "intent": None,
        "route": {},
        "retrieved": [],
        "answer": None,
        "citations": [],
        "confidence": None,
        "review": {},
        "report": {},
        "degraded": [],
        "errors": [],
        "trace": [],
        "status": "running",
        "retries": 0,
        "rework": False,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "started_ts": time.time(),
        "finished_ts": None,
        "metrics": {},
    }
    validate(state)
    return state


def validate(state):
    missing = [key for key in REQUIRED_KEYS if key not in state]
    if missing:
        raise StateValidationError("状态缺少必要字段：%s" % "、".join(missing))
    if not isinstance(state["trace"], list) or not isinstance(state["degraded"], list):
        raise StateValidationError("trace / degraded 必须为列表")
    if state["status"] not in ("running", "completed", "halted", "failed", "interrupted"):
        raise StateValidationError("非法的状态值：%s" % state["status"])
    return True


def add_degrade(state, code, message, level="warning"):
    """降级必须可见：统一记录在 state.degraded，最终随答案/报告输出。"""
    item = {"code": code, "message": message, "level": level, "at": time.strftime("%H:%M:%S")}
    if item not in state["degraded"]:
        state["degraded"].append(item)
    return item


def add_error(state, scope, message):
    state["errors"].append({"scope": scope, "message": str(message), "at": time.strftime("%H:%M:%S")})


def append_history(state, role, content):
    state.setdefault("history", []).append({"role": role, "content": content, "at": time.strftime("%Y-%m-%d %H:%M:%S")})


def public_view(state):
    """返回给前端的状态视图（去掉内部时间戳等噪声）。"""
    return {
        "thread_id": state.get("thread_id"),
        "tenant_id": state.get("tenant_id"),
        "user_id": state.get("user_id"),
        "intent": state.get("intent"),
        "route": state.get("route"),
        "status": state.get("status"),
        "answer": state.get("answer"),
        "citations": state.get("citations"),
        "confidence": state.get("confidence"),
        "retrieved": [
            {
                "reg_id": item.get("reg_id"),
                "doc_title": item.get("doc_title"),
                "clause_no": item.get("clause_no"),
                "status": item.get("status"),
                "final": item.get("final"),
                "channels": item.get("channels"),
                "snippet": item.get("snippet"),
            }
            for item in state.get("retrieved", [])
        ],
        "review": state.get("review"),
        "report": state.get("report"),
        "degraded": state.get("degraded"),
        "errors": state.get("errors"),
        "trace": state.get("trace"),
        "metrics": state.get("metrics"),
        "created_at": state.get("created_at"),
    }
