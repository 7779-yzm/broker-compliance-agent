# -*- coding: utf-8 -*-
"""检查点：把每个节点的状态快照写入仓储层。

对应生产环境 LangGraph Checkpointer → PostgreSQL。接口保持：
  save_step(thread_id, seq, node, status, elapsed_ms, state)
  load(thread_id) -> (state, last_node, seq) | None
"""


class Checkpointer:
    def __init__(self, repository):
        self.repo = repository

    def save_step(self, thread_id, seq, node, status, elapsed_ms, state):
        self.repo.add_step(thread_id, seq, node, status, elapsed_ms, state)

    def load(self, thread_id):
        latest = self.repo.latest_step(thread_id)
        if not latest:
            return None
        return latest["state"], latest["node"], latest["seq"]

    def steps(self, thread_id):
        return self.repo.get_steps(thread_id)
