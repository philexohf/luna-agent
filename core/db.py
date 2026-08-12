"""SQLite 基础设施 — 连接管理 + schema 初始化。

商业化存储落地的第一块（见设计文档 §28.9）：llm_usage 用量表先行，
audit_log / sessions 表按需在此扩展。每次操作开短连接（计数频率低），
WAL 模式保证读写并发；任何调用方不直接持连接跨线程。

用法:
    with closing(open_db(path)) as conn:
        conn.execute(...)
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'default',
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    request_type TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_ts ON llm_usage(ts);
CREATE INDEX IF NOT EXISTS idx_llm_usage_user ON llm_usage(user_id);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'default',
    event_type TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'ok',
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_audit_event ON audit_log(event_type);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT 'default',
    style TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT 'plan',
    messages TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_style ON sessions(style, user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_created ON sessions(created_at);

CREATE TABLE IF NOT EXISTS session_autosave (
    style TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'default',
    phase TEXT NOT NULL DEFAULT 'plan',
    title TEXT NOT NULL DEFAULT '',
    messages TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (style, user_id)
);
"""


def open_db(db_path: str | Path) -> sqlite3.Connection:
    """打开（必要时创建）数据库并保证 schema 就绪。

    库文件已存在时跳过 DDL（8 条 CREATE 语句在每次连接都执行会拖慢高频写路径，
    如每次工具调用的审计落库）；仅首次建库时执行 schema。
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    first_create = not path.exists()
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    if first_create:
        conn.executescript(_SCHEMA)
        conn.commit()
    return conn
