# -*- coding: utf-8 -*-
"""仓储层：会话状态、长期记忆、报送记录、审计留痕、上传文档。

默认 SQLite（零依赖启动）；设置 COMPLIANCE_PG_DSN 后自动切 PostgreSQL。
两张表结构同构，SQL 通过方言适配，业务层不感知底层数据库。
"""

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta

from config import PG_DSN, SCHEMA_PATH, SQLITE_PATH


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(value, default):
    if not value:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class Repository:
    def __init__(self):
        self.backend = "postgresql" if PG_DSN else "sqlite"
        self._write_lock = threading.RLock()
        if self.backend == "sqlite":
            os.makedirs(os.path.dirname(SQLITE_PATH) or ".", exist_ok=True)
            self._conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    # ------------------------------------------------------------ 连接与方言
    def _sql(self, sql):
        return sql if self.backend == "sqlite" else sql.replace("?", "%s")

    @contextmanager
    def _cursor(self, write=False):
        if self.backend == "sqlite":
            lock = self._write_lock if write else None
            if lock:
                lock.acquire()
            try:
                cursor = self._conn.cursor()
                yield cursor
                if write:
                    self._conn.commit()
            finally:
                if write:
                    self._conn.rollback()
                cursor.close()
                if lock:
                    lock.release()
        else:
            import psycopg2
            import psycopg2.extras
            conn = psycopg2.connect(PG_DSN)
            try:
                cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
                yield cursor
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cursor.close()
                conn.close()

    def _init_schema(self):
        with open(SCHEMA_PATH, "r", encoding="utf-8") as fp:
            script = fp.read()
        if self.backend == "postgresql":
            script = script.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
            statements = [s.strip() for s in script.split(";") if s.strip()]
            with self._cursor(write=True) as cur:
                for statement in statements:
                    cur.execute(statement)
        else:
            self._conn.executescript(script)
            self._conn.commit()

    def _rows(self, sql, params=()):
        with self._cursor() as cur:
            cur.execute(self._sql(sql), params)
            return [dict(row) for row in cur.fetchall()]

    def _execute(self, sql, params=()):
        with self._cursor(write=True) as cur:
            cur.execute(self._sql(sql), params)
            return cur.rowcount

    # ------------------------------------------------------------ 会话
    def upsert_session(self, thread_id, tenant_id, user_id, intent, status, summary="", degraded=None, meta=None):
        existing = self._rows("SELECT thread_id FROM sessions WHERE thread_id = ?", (thread_id,))
        payload = (
            intent or "",
            status,
            summary or "",
            _dumps(degraded or []),
            _dumps(meta or {}),
            now_str(),
        )
        if existing:
            self._execute(
                "UPDATE sessions SET intent=?, status=?, summary=?, degraded=?, meta=?, updated_at=? WHERE thread_id=?",
                payload + (thread_id,),
            )
        else:
            self._execute(
                "INSERT INTO sessions (intent, status, summary, degraded, meta, updated_at, thread_id, tenant_id, user_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                payload + (thread_id, tenant_id, user_id, now_str()),
            )

    def touch_session(self, thread_id, status=None, summary=None):
        if status:
            self._execute("UPDATE sessions SET status=?, updated_at=? WHERE thread_id=?", (status, now_str(), thread_id))
        elif summary is not None:
            self._execute("UPDATE sessions SET summary=?, updated_at=? WHERE thread_id=?", (summary, now_str(), thread_id))
        else:
            self._execute("UPDATE sessions SET updated_at=? WHERE thread_id=?", (now_str(), thread_id))

    def get_session(self, thread_id, tenant_id=None):
        if tenant_id:
            rows = self._rows("SELECT * FROM sessions WHERE thread_id=? AND tenant_id=?", (thread_id, tenant_id))
        else:
            rows = self._rows("SELECT * FROM sessions WHERE thread_id=?", (thread_id,))
        if not rows:
            return None
        session = rows[0]
        session["degraded"] = _loads(session.get("degraded"), [])
        session["meta"] = _loads(session.get("meta"), {})
        return session

    def list_sessions(self, tenant_id, limit=50, offset=0, intent=None, status=None, keyword=None):
        sql = "SELECT thread_id, tenant_id, user_id, intent, status, summary, degraded, meta, created_at, updated_at " \
              "FROM sessions WHERE tenant_id=?"
        params = [tenant_id]
        if intent:
            sql += " AND intent=?"
            params.append(intent)
        if status:
            sql += " AND status=?"
            params.append(status)
        if keyword:
            sql += " AND (thread_id LIKE ? OR summary LIKE ? OR user_id LIKE ?)"
            params.extend(["%%%s%%" % keyword] * 3)
        sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = self._rows(sql, tuple(params))
        for row in rows:
            row["degraded"] = _loads(row.get("degraded"), [])
            row["meta"] = _loads(row.get("meta"), {})
        return rows

    def count_sessions(self, tenant_id):
        rows = self._rows("SELECT COUNT(*) AS c FROM sessions WHERE tenant_id=?", (tenant_id,))
        return int(rows[0]["c"]) if rows else 0

    def add_step(self, thread_id, seq, node, status, elapsed_ms, state):
        existing = self._rows("SELECT id FROM steps WHERE thread_id=? AND seq=?", (thread_id, seq))
        if existing:
            self._execute(
                "UPDATE steps SET node=?, status=?, elapsed_ms=?, state=?, created_at=? WHERE thread_id=? AND seq=?",
                (node, status, int(elapsed_ms), _dumps(state), now_str(), thread_id, seq),
            )
        else:
            self._execute(
                "INSERT INTO steps (thread_id, seq, node, status, elapsed_ms, state, created_at) VALUES (?,?,?,?,?,?,?)",
                (thread_id, seq, node, status, int(elapsed_ms), _dumps(state), now_str()),
            )

    def get_steps(self, thread_id):
        rows = self._rows("SELECT * FROM steps WHERE thread_id=? ORDER BY seq", (thread_id,))
        for row in rows:
            row["state"] = _loads(row.get("state"), {})
        return rows

    def latest_step(self, thread_id):
        rows = self._rows("SELECT * FROM steps WHERE thread_id=? ORDER BY seq DESC LIMIT 1", (thread_id,))
        if not rows:
            return None
        row = rows[0]
        row["state"] = _loads(row.get("state"), {})
        return row

    # ------------------------------------------------------------ 长期记忆
    def save_memory(self, tenant_id, user_id, thread_id, intent, route, question, answer, citations, confidence, degraded):
        self._execute(
            "INSERT INTO memories (tenant_id, user_id, thread_id, intent, route, question, answer, citations, confidence, degraded, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (tenant_id, user_id, thread_id, intent, route, question or "", answer or "",
             _dumps(citations or []), float(confidence or 0), _dumps(degraded or []), now_str()),
        )

    def list_memories(self, tenant_id, user_id=None, limit=50):
        sql = "SELECT * FROM memories WHERE tenant_id=?"
        params = [tenant_id]
        if user_id:
            sql += " AND user_id=?"
            params.append(user_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = self._rows(sql, tuple(params))
        for row in rows:
            row["citations"] = _loads(row.get("citations"), [])
            row["degraded"] = _loads(row.get("degraded"), [])
        return rows

    # ------------------------------------------------------------ 报送
    def save_report(self, tenant_id, user_id, thread_id, report_type, report_name, period, status, checks, artifacts):
        self._execute(
            "INSERT INTO reports (tenant_id, user_id, thread_id, report_type, report_name, period, status, checks, artifacts, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (tenant_id, user_id, thread_id, report_type, report_name, period or "", status,
             _dumps(checks or {}), _dumps(artifacts or []), now_str()),
        )
        rows = self._rows("SELECT MAX(id) AS id FROM reports WHERE tenant_id=?", (tenant_id,))
        return rows[0]["id"] if rows else None

    def list_reports(self, tenant_id, limit=50):
        rows = self._rows("SELECT * FROM reports WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?", (tenant_id, limit))
        for row in rows:
            row["checks"] = _loads(row.get("checks"), {})
            row["artifacts"] = _loads(row.get("artifacts"), [])
        return rows

    # ------------------------------------------------------------ 审计
    def add_audit(self, tenant_id, thread_id, action, detail):
        self._execute(
            "INSERT INTO audits (tenant_id, thread_id, action, detail, created_at) VALUES (?,?,?,?,?)",
            (tenant_id, thread_id, action, _dumps(detail or {}), now_str()),
        )

    def list_audits(self, tenant_id, thread_id=None, limit=100):
        sql = "SELECT * FROM audits WHERE tenant_id=?"
        params = [tenant_id]
        if thread_id:
            sql += " AND thread_id=?"
            params.append(thread_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = self._rows(sql, tuple(params))
        for row in rows:
            row["detail"] = _loads(row.get("detail"), {})
        return rows

    # ------------------------------------------------------------ 上传文档
    def save_upload(self, doc_id, tenant_id, user_id, title, doc_type, pages, meta):
        self._execute(
            "INSERT INTO uploads (doc_id, tenant_id, user_id, title, doc_type, pages, meta, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (doc_id, tenant_id, user_id, title, doc_type or "", _dumps(pages), _dumps(meta or {}), now_str()),
        )

    def get_upload(self, doc_id, tenant_id):
        rows = self._rows("SELECT * FROM uploads WHERE doc_id=? AND tenant_id=?", (doc_id, tenant_id))
        if not rows:
            return None
        row = rows[0]
        row["pages"] = _loads(row.get("pages"), [])
        row["meta"] = _loads(row.get("meta"), {})
        return row

    def list_uploads(self, tenant_id, limit=50):
        rows = self._rows("SELECT * FROM uploads WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?", (tenant_id, limit))
        for row in rows:
            row["pages"] = _loads(row.get("pages"), [])
            row["meta"] = _loads(row.get("meta"), {})
        return rows

    # ------------------------------------------------------------ 统计与留存
    def stats(self, tenant_id):
        sessions = self._rows(
            "SELECT thread_id, intent, status, degraded, meta, created_at FROM sessions WHERE tenant_id=? ORDER BY created_at DESC LIMIT 500",
            (tenant_id,),
        )
        total = self.count_sessions(tenant_id)
        today = datetime.now().strftime("%Y-%m-%d")
        today_count = sum(1 for s in sessions if str(s.get("created_at", "")).startswith(today))
        intents = {}
        degraded_count = 0
        review_ms = []
        gate_pass = 0
        gate_total = 0
        for session in sessions:
            intents[session.get("intent") or "unknown"] = intents.get(session.get("intent") or "unknown", 0) + 1
            if _loads(session.get("degraded"), []):
                degraded_count += 1
            meta = _loads(session.get("meta"), {})
            if session.get("intent") == "review" and meta.get("review_ms"):
                review_ms.append(float(meta["review_ms"]))
            gate = meta.get("gate") or {}
            if "passed" in gate:
                gate_total += 1
                if gate.get("passed"):
                    gate_pass += 1
        reports = self._rows("SELECT status FROM reports WHERE tenant_id=? ORDER BY id DESC LIMIT 500", (tenant_id,))
        mem = self._rows("SELECT COUNT(*) AS c FROM memories WHERE tenant_id=?", (tenant_id,))
        return {
            "sessions_total": total,
            "sessions_today": today_count,
            "intents": intents,
            "degraded_sessions": degraded_count,
            "avg_review_ms": round(sum(review_ms) / len(review_ms)) if review_ms else 0,
            "gate_pass_rate": round(gate_pass / gate_total, 4) if gate_total else None,
            "reports_total": len(reports),
            "reports_passed": sum(1 for r in reports if r.get("status") == "exported"),
            "memories_total": int(mem[0]["c"]) if mem else 0,
        }

    def archive_expired_sessions(self, days):
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        return self._execute("UPDATE sessions SET archived=1 WHERE created_at < ? AND archived=0", (cutoff,))

    def purge_expired_audits(self, years):
        cutoff = (datetime.now() - timedelta(days=365 * years)).strftime("%Y-%m-%d %H:%M:%S")
        return self._execute("DELETE FROM audits WHERE created_at < ?", (cutoff,))
