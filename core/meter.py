"""流量计量 — LLM 调用用量落 SQLite（llm_usage 表）。

商业计费 / 用量分析的基础：每次 LLM 请求一条记录（含 token 统计）。
provider 未上报 usage 时也记录一条请求（tokens=0），保证请求计数完整；
计量失败（磁盘/SQLite 异常）静默跳过，不阻断教学对话主流程。

使用方式:
    meter = Meter(db_path)
    meter.record(UsageRecord(provider="deepseek", model="deepseek-chat", ...), user_id="default")
    meter.summary(days=7)
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from typing import Any

from .db import open_db


@dataclass
class UsageRecord:
    provider: str
    model: str
    request_type: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class Meter:
    """流量计量器：record() 落库，summary() 按日聚合。"""

    def __init__(self, db_path: str, enabled: bool = True):
        self.db_path = db_path
        self.enabled = enabled

    def record(self, record: UsageRecord, user_id: str = "default") -> None:
        """记录一次 LLM 调用用量。失败静默跳过（计量不阻断主流程）。"""
        if not self.enabled:
            return
        try:
            with closing(open_db(self.db_path)) as conn:
                conn.execute(
                    "INSERT INTO llm_usage (ts, user_id, provider, model, request_type,"
                    " prompt_tokens, completion_tokens, total_tokens)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        time.strftime("%Y-%m-%dT%H:%M:%S"),
                        user_id,
                        record.provider,
                        record.model,
                        record.request_type,
                        record.prompt_tokens,
                        record.completion_tokens,
                        record.total_tokens,
                    ),
                )
                conn.commit()
        except sqlite3.Error:
            pass  # 计量失败不影响教学主流程

    def summary(self, days: int = 7, user_id: str | None = None) -> dict[str, Any]:
        """按日聚合：请求数 / prompt / completion / total token，最新在前。

        user_id：None = 全量（管理员视图）；非 None 只聚合该用户（v2.14 账户隔离）。
        """
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))
        try:
            with closing(open_db(self.db_path)) as conn:
                sql = (
                    "SELECT substr(ts, 1, 10) AS day,"
                    " COUNT(*) AS requests,"
                    " COALESCE(SUM(prompt_tokens), 0),"
                    " COALESCE(SUM(completion_tokens), 0),"
                    " COALESCE(SUM(total_tokens), 0)"
                    " FROM llm_usage WHERE ts >= ?"
                )
                params: list[Any] = [since]
                if user_id is not None:
                    sql += " AND user_id = ?"
                    params.append(user_id)
                rows = conn.execute(sql + " GROUP BY day ORDER BY day DESC", params).fetchall()
        except sqlite3.Error:
            return {"days": days, "total_requests": 0, "total_tokens": 0, "by_day": []}
        return {
            "days": days,
            "total_requests": sum(r[1] for r in rows),
            "total_tokens": sum(r[4] for r in rows),
            "by_day": [
                {
                    "day": r[0],
                    "requests": r[1],
                    "prompt_tokens": r[2],
                    "completion_tokens": r[3],
                    "total_tokens": r[4],
                }
                for r in rows
            ],
        }

    def today(self, user_id: str | None = None) -> dict[str, Any]:
        """今日（自然日，本地时区午夜起）聚合——UI「今日Token总量」的数据源。

        与 summary(days=1) 的滚动 24 小时窗口不同：本方法午夜自动归零
        （曾因滚动窗口导致「今日」数据永不归零）。
        user_id：None = 全量（管理员视图）；非 None 只聚合该用户（v2.14 账户隔离）。
        """
        since = time.strftime("%Y-%m-%dT00:00:00")
        day = time.strftime("%Y-%m-%d")
        try:
            with closing(open_db(self.db_path)) as conn:
                sql = (
                    "SELECT COUNT(*),"
                    " COALESCE(SUM(prompt_tokens), 0),"
                    " COALESCE(SUM(completion_tokens), 0),"
                    " COALESCE(SUM(total_tokens), 0)"
                    " FROM llm_usage WHERE ts >= ?"
                )
                params: list[Any] = [since]
                if user_id is not None:
                    sql += " AND user_id = ?"
                    params.append(user_id)
                row = conn.execute(sql, params).fetchone()
        except sqlite3.Error:
            # 与成功路径同形状（键集一致），调用方按契约取键不会 KeyError
            return {
                "day": day,
                "total_requests": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
        return {
            "day": day,
            "total_requests": row[0],
            "prompt_tokens": row[1],
            "completion_tokens": row[2],
            "total_tokens": row[3],
        }
