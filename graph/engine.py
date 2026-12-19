# -*- coding: utf-8 -*-
"""轻量状态图执行器（与 LangGraph 的节点/条件边/检查点语义一致）。

设计目标：在不引入外部依赖的前提下，提供生产可用的多 Agent 编排能力；
若后续切换到 langgraph，只需把 NODES 注册到官方 StateGraph，节点函数无需改动。
"""

import time

from graph.state import add_error, validate


class GraphDefinitionError(ValueError):
    pass


class StateGraph:
    def __init__(self, name, max_steps=40):
        self.name = name
        self.max_steps = max_steps
        self.nodes = {}
        self.edges = {}
        self.entry = None

    def add_node(self, name, handler):
        if name in self.nodes:
            raise GraphDefinitionError("节点重复注册：%s" % name)
        self.nodes[name] = handler
        return self

    def add_conditional_edges(self, name, router):
        self.edges[name] = router
        return self

    def set_entry(self, name):
        self.entry = name
        return self

    def compile(self):
        if not self.entry or self.entry not in self.nodes:
            raise GraphDefinitionError("入口节点未定义")
        for name, handler in self.nodes.items():
            if not callable(handler):
                raise GraphDefinitionError("节点不可调用：%s" % name)
        return self

    def next_node(self, node, state):
        router = self.edges.get(node)
        if not router:
            return None
        target = router(state)
        if target and target not in self.nodes:
            raise GraphDefinitionError("条件边指向未知节点：%s -> %s" % (node, target))
        return target

    def invoke(self, state, checkpointer=None, on_event=None, resume=False):
        validate(state)
        seq = 0
        current = self.entry

        if resume and checkpointer:
            loaded = checkpointer.load(state["thread_id"])
            if loaded:
                saved, last_node, last_seq = loaded
                request = state.get("request")
                saved["request"] = request
                saved["status"] = "running"
                saved["degraded"] = saved.get("degraded", [])
                state = saved
                seq = last_seq
                current = self.next_node(last_node, state)
                if current is None:
                    state["status"] = "completed"
                    return state

        steps = 0
        while current:
            handler = self.nodes[current]
            started = time.time()
            status = "ok"
            try:
                result = handler(state)
                if isinstance(result, dict):
                    state = result
            except Exception as exc:  # 节点级异常：记录并终止，避免带病继续
                status = "error"
                state["status"] = "failed"
                add_error(state, current, "%s: %s" % (type(exc).__name__, exc))
            elapsed_ms = int((time.time() - started) * 1000)

            seq += 1
            steps += 1
            entry = {
                "seq": seq,
                "node": current,
                "status": status,
                "ms": elapsed_ms,
                "intent": state.get("intent"),
                "at": time.strftime("%H:%M:%S"),
            }
            state.setdefault("trace", []).append(entry)
            if checkpointer:
                try:
                    checkpointer.save_step(state["thread_id"], seq, current, status, elapsed_ms, state)
                except Exception as exc:
                    add_error(state, "checkpointer", str(exc))
            if on_event:
                try:
                    on_event({"type": "node", "step": entry})
                except Exception:
                    pass

            if status == "error":
                break
            validate(state)
            current = self.next_node(current, state)
            if steps >= self.max_steps:
                state["status"] = "failed"
                add_error(state, "graph", "超过最大执行步数 %d，疑似条件边死循环" % self.max_steps)
                break

        state["finished_ts"] = time.time()
        if state["status"] == "running":
            state["status"] = "completed"
        state.setdefault("metrics", {})["total_ms"] = int((state["finished_ts"] - state.get("started_ts", state["finished_ts"])) * 1000)
        if on_event:
            try:
                on_event({"type": "done", "status": state["status"], "metrics": state["metrics"]})
            except Exception:
                pass
        return state
