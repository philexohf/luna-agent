"""审计日志 — 安全审计轨迹落 SQLite（audit_log 表）。

谁在什么时候对什么做了什么、结果如何——工具调用（含 veto 拒绝）、
阶段/风格切换、审批请求、错误，全部留痕。数据与用量同库（meter.db）。

两条接入路径（均为横切挂载，不侵入主流程）：
  - 工具调用：post hook 记录执行结果；veto 拒绝经 EventBus 的 TOOL_VETO 事件
    （agent 在 veto 处发射，audit 订阅即得拒绝理由）
  - 状态类事件：订阅 EventBus 的 phase_change / style_change /
    confirm_required / error / tool_veto

审计写入失败静默跳过（主流程优先）；每天首次写入时清理 keep_days 前的
旧记录，防止长期运行表无限膨胀。
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from typing import Any

from .db import open_db


class AuditLogger:
    """审计记录器：record() 落库，query() 查询，每天自动清理旧数据。"""

    def __init__(self, db_path: str, enabled: bool = True, keep_days: int = 30, user_id: str = "default"):
        self.db_path = db_path
        self.enabled = enabled
        self.keep_days = keep_days
        # 归属用户（v2.14）：per-agent 实例即 per-user，写入默认带本用户，查询按用户隔离
        self.user_id = user_id
        self._last_clean_day = ""

    # ---------- 接入点 ----------

    def subscribe(self, bus) -> None:
        """订阅 EventBus 事件（v2.26 评审方案 B：工具记录改消费 TOOL_DONE 的 status）。

        单一事实来源：失败判定不再由审计自行推断（原 post_tool_hook 只列 4 个前缀，
        doom-loop/路径越出/受保护区域/参数校验失败 等安全拦截被记成 ok）——
        权威判定来自 agent._tool_status（FAILED_MARKERS），且覆盖全部路径
        （含 interrupted——原 hook 挂在 _execute_tool 内不覆盖）。
        """
        bus.on("phase_change", lambda e: self.record("phase_change", e.data.get("to", ""), detail={"from": e.data.get("from", "")}))
        bus.on("style_change", lambda e: self.record("style_change", e.data.get("to", ""), detail={"from": e.data.get("from", "")}))
        bus.on("confirm_required", lambda e: self.record("confirm_required", e.data.get("tool", ""), detail={"args": _summarize(e.data.get("arguments", {}))}))
        bus.on("tool_veto", lambda e: self.record("tool_start", e.data.get("name", ""), outcome="veto", detail={"args": _summarize(e.data.get("arguments", {})), "reason": str(e.data.get("reason", ""))[:300]}))
        bus.on("error", lambda e: self.record("error", e.data.get("source", ""), outcome="failed", detail={"message": str(e.data.get("message", ""))[:300]}))
        bus.on("tool_done", lambda e: self._record_tool_done(e))

    def _record_tool_done(self, e) -> None:
        """消费 TOOL_DONE 事件：status 为权威终态（failed/interrupted/success）。"""
        data = e.data or {}
        status = str(data.get("status", "success"))
        outcome = {
            "failed": "failed",
            "interrupted": "interrupted",
        }.get(status, "ok")
        self.record(
            "tool_done", str(data.get("name", "")),
            outcome=outcome,
            detail={"args": str(data.get("args", ""))[:300], "result": str(data.get("result", ""))[:300]},
        )

    # ---------- 核心 ----------

    def record(self, event_type: str, target: str = "", outcome: str = "ok", detail: dict[str, Any] | None = None, user_id: str | None = None) -> None:
        """写一条审计记录。失败静默跳过，不阻断主流程。user_id 缺省用实例归属。"""
        if not self.enabled:
            return
        self._maybe_clean()
        try:
            with closing(open_db(self.db_path)) as conn:
                conn.execute(
                    "INSERT INTO audit_log (ts, user_id, event_type, target, outcome, detail)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        time.strftime("%Y-%m-%dT%H:%M:%S"),
                        user_id or self.user_id,
                        event_type,
                        str(target)[:100],
                        outcome,
                        json.dumps(detail or {}, ensure_ascii=False)[:2000],
                    ),
                )
                conn.commit()
        except sqlite3.Error:
            pass  # 审计失败不影响主流程

    def query(self, days: int = 7, limit: int = 200, event_type: str = "", user_id: str | None = None) -> list[dict[str, Any]]:
        """查询审计记录，最新在前；event_type 可选过滤。

        user_id：None = 不过滤（管理员全量视图）；非 None 只返回该用户的记录
        （v2.14 多账户隔离——审计 detail 含工具参数/命令全文，普通账户不得互相可见）。
        """
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))
        sql = "SELECT ts, user_id, event_type, target, outcome, detail FROM audit_log WHERE ts >= ?"
        params: list[Any] = [since]
        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(user_id)
        if event_type:
            sql += " AND event_type = ?"
            params.append(event_type)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 1000)))
        try:
            with closing(open_db(self.db_path)) as conn:
                rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        return [
            {
                "ts": r[0], "user_id": r[1], "event_type": r[2],
                "target": r[3], "outcome": r[4], "detail": _load_json(r[5]),
                # 前端展示别名（v2.24）：created_at = ts、summary = target——此前前端按
                # created_at/summary 读导致时间与摘要列空白（只有类型可见）
                "created_at": r[0],
                "summary": r[3] or r[2],
            }
            for r in rows
        ]

    def _maybe_clean(self) -> None:
        """每天首次写入时清理 keep_days 前的记录（防表无限膨胀）。"""
        if self.keep_days <= 0:
            return
        today = time.strftime("%Y-%m-%d")
        if today == self._last_clean_day:
            return
        self._last_clean_day = today
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - self.keep_days * 86400))
        try:
            with closing(open_db(self.db_path)) as conn:
                conn.execute("DELETE FROM audit_log WHERE ts < ?", (cutoff,))
                conn.commit()
        except sqlite3.Error:
            pass


def _summarize(value: dict[str, Any], max_len: int = 200) -> str:
    """参数摘要：JSON 截断，避免审计表被巨型参数撑爆。"""
    text = json.dumps(value, ensure_ascii=False)
    return text[:max_len]


def _load_json(text: str) -> dict[str, Any]:
    try:
        return json.loads(text or "{}")
    except ValueError:
        return {}
