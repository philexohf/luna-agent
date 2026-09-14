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
    compaction TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_style ON sessions(style, user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_created ON sessions(created_at);

CREATE TABLE IF NOT EXISTS session_autosave (
    style TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'default',
    phase TEXT NOT NULL DEFAULT 'plan',
    mode TEXT NOT NULL DEFAULT 'teaching',
    title TEXT NOT NULL DEFAULT '',
    messages TEXT NOT NULL DEFAULT '[]',
    compaction TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (style, user_id)
);
"""


_schema_done: set = set()


def open_db(db_path: str | Path) -> sqlite3.Connection:
    """打开（必要时创建）数据库并保证 schema 就绪。

    DDL 幂等（IF NOT EXISTS），按库路径每进程只执行一次：进程冷启动后的首次
    连接会补建上次运行新增的表（如未来迁移添加的 accounts 表）——不能用
    `path.exists()` 判断（文件存在 ≠ 表齐全，旧库缺新表会静默不建）；
    高频写路径（每次工具调用的审计落库）不重复执行 DDL。
    """
    path = Path(db_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    if path not in _schema_done:
        conn.executescript(_SCHEMA)
        # 存量库迁移（2026-09-04）：compaction 列补建——重复执行幂等（列已存在则跳过）
        for _table in ("sessions", "session_autosave"):
            try:
                conn.execute(f"ALTER TABLE {_table} ADD COLUMN compaction TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                pass
        # 存量库迁移（2026-09-14）：session_autosave.mode 列补建（casual 记忆门控随会话恢复）
        try:
            conn.execute(
                "ALTER TABLE session_autosave ADD COLUMN mode TEXT NOT NULL DEFAULT 'teaching'"
            )
        except sqlite3.OperationalError:
            pass
        conn.commit()
        _schema_done.add(path)
    return conn
