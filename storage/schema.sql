-- 平台存储结构：SQLite 与 PostgreSQL 同构（Repository 负责方言差异）
-- 会话状态（短期记忆）按 thread_id 落库，支撑断点续跑与审计回溯
CREATE TABLE IF NOT EXISTS sessions (
    thread_id   TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    intent      TEXT,
    status      TEXT NOT NULL,
    summary     TEXT,
    degraded    TEXT,
    meta        TEXT,
    archived    INTEGER DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    node        TEXT NOT NULL,
    status      TEXT NOT NULL,
    elapsed_ms  INTEGER NOT NULL,
    state       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (thread_id, seq)
);

-- 长期记忆：user_id + tenant_id 隔离，记录意图、支路、答案、依据、出处、置信度、降级标记
CREATE TABLE IF NOT EXISTS memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id   TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    thread_id   TEXT NOT NULL,
    intent      TEXT,
    route       TEXT,
    question    TEXT,
    answer      TEXT,
    citations   TEXT,
    confidence  REAL,
    degraded    TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id   TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    thread_id   TEXT NOT NULL,
    report_type TEXT NOT NULL,
    report_name TEXT,
    period      TEXT,
    status      TEXT NOT NULL,
    checks      TEXT,
    artifacts   TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id   TEXT NOT NULL,
    thread_id   TEXT,
    action      TEXT NOT NULL,
    detail      TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS uploads (
    doc_id      TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    title       TEXT NOT NULL,
    doc_type    TEXT,
    pages       TEXT NOT NULL,
    meta        TEXT,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_tenant ON sessions (tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_steps_thread ON steps (thread_id, seq);
CREATE INDEX IF NOT EXISTS idx_memories_tenant_user ON memories (tenant_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_reports_tenant ON reports (tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audits_tenant ON audits (tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_uploads_tenant ON uploads (tenant_id, created_at);
