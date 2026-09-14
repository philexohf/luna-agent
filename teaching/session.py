"""会话持久化 —— 保存/恢复/导出教学对话。

双后端实现（SessionBackend ABC，见 engine/storage.py）：
  - SessionManager（文件后端，默认）：sessions/<style>/<user>/<uuid>.json（v2.14 起按用户隔离）
  - SqliteSessionBackend（SQLite 后端，多实例部署时经 create_session_manager 切换）

用途：
    mgr = create_session_manager(agent_root)                # 默认文件后端
    mgr = create_session_manager(agent_root, backend="sqlite")
    mgr.save(messages, style, phase, title) → session_id
    mgr.load(session_id) → dict（含 messages/meta）
    mgr.list(style) → [dict, ...]
    mgr.delete(session_id)
    mgr.export_markdown(session_id) → str
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from typing import Any

from luna_agent.engine.db import open_db
from luna_agent.engine.messages import content_text
from luna_agent.engine.storage import SessionBackend

_USER_SAFE_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")
_LEGACY_MIGRATE_LOCK = threading.Lock()
# 压缩状态载荷（boundary+summary）落盘上限（v2.28）：摘要远小于窗口，防御性截断防脏数据
_COMPACTION_SUMMARY_MAX = 200_000


def _serialize_compaction(compaction: dict[str, Any] | None) -> dict[str, Any] | None:
    """压缩状态序列化：boundary(int≥0) + summary(str 截断)。

    boundary 可单独 >0 而 summary 为空（恢复期无 LLM 的边界兜底修剪），也必须持久化，
    否则重启后历史被重新全额计数（进度条回满）。
    """
    if not isinstance(compaction, dict):
        return None
    boundary = compaction.get("boundary")
    summary = compaction.get("summary")
    if not isinstance(boundary, int) or isinstance(boundary, bool) or boundary < 0:
        return None
    summary = summary if isinstance(summary, str) else ""
    if boundary <= 0 and not summary:
        return None
    return {
        "boundary": boundary,
        "summary": summary[:_COMPACTION_SUMMARY_MAX],
    }


def _safe_user(user_id: str) -> str:
    s = _USER_SAFE_RE.sub("-", str(user_id)).strip("-").lower()
    return s or "default"


def migrate_legacy_sessions(agent_root: str) -> int:
    """把旧布局 sessions/<style>/*.json 迁到 sessions/<style>/default/（一次性、幂等、线程安全）。

    旧文件后端无用户维度，历史会话都属于单用户（default）；多学员（ADR #19）后
    路径带用户子目录，存量文件不迁移会被「看不见」，故启动时搬一次。
    返回搬移文件数。
    """
    with _LEGACY_MIGRATE_LOCK:
        sessions_root = os.path.join(os.path.abspath(agent_root), "sessions")
        if not os.path.isdir(sessions_root):
            return 0
        moved = 0
        for style in os.listdir(sessions_root):
            style_dir = os.path.join(sessions_root, style)
            if not os.path.isdir(style_dir):
                continue
            dst = os.path.join(style_dir, "default")
            for fname in os.listdir(style_dir):
                src = os.path.join(style_dir, fname)
                if not (fname.endswith(".json") or fname.endswith(".md")):
                    continue
                os.makedirs(dst, exist_ok=True)
                target = os.path.join(dst, fname)
                if os.path.exists(target):
                    continue
                try:
                    os.replace(src, target)
                    moved += 1
                except OSError:
                    pass
        return moved


class SessionManager(SessionBackend):
    """教学对话会话的保存/加载/导出管理器（文件后端，v2.14 起按用户隔离）。"""

    def __init__(self, agent_root: str, max_per_style: int = 20, user_id: str = "default"):
        self._base = os.path.join(agent_root, "sessions")
        self._max_per_style = max_per_style
        self.user_id = user_id
        self._user = _safe_user(user_id)
        os.makedirs(self._base, exist_ok=True)

    def _style_dir(self, style: str) -> str:
        """当前用户的 style 目录：sessions/<style>/<safe_user>/（v2.14 用户隔离）。"""
        return os.path.join(self._base, style, self._user)

    # -----------------------------------------------------------------
    # CRUD
    # -----------------------------------------------------------------

    def save(
        self,
        messages: list[dict[str, Any]],
        style: str,
        phase: str,
        title: str = "",
        compaction: dict[str, Any] | None = None,
    ) -> str:
        """保存当前对话为会话文件，返回 session_id。"""
        sid = uuid.uuid4().hex[:12]
        ts = time.strftime("%Y-%m-%dT%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
        session = {
            "id": sid,
            "title": title.strip()[:100] or "未命名会话",
            "style": style,
            "phase": phase,
            "created_at": ts,
            "message_count": len(messages),
            "messages": self._serialize_messages(messages),
        }
        comp = _serialize_compaction(compaction)
        if comp:
            session["compaction"] = comp
        dirpath = self._style_dir(style)
        os.makedirs(dirpath, exist_ok=True)
        fpath = os.path.join(dirpath, f"{sid}.json")
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump(session, f, ensure_ascii=False, indent=2)
        # 防膨胀：每 style 会话数超上限时清理最旧的（保留最新）
        self._trim_style(style)
        return sid

    def _trim_style(self, style: str, max_keep: int | None = None) -> int:
        """删除该 style 下最旧的会话文件（不含 autosave），返回删除数。"""
        limit = max_keep if max_keep is not None else self._max_per_style
        if limit <= 0:
            return 0
        sessions = self.list_sessions(style)
        if len(sessions) <= limit:
            return 0
        removed = 0
        for s in sorted(sessions, key=lambda x: x.get("created_at", "")):
            if len(sessions) - removed <= limit:
                break
            if self.delete(s.get("id", "")):
                removed += 1
        return removed

    def load(self, session_id: str) -> dict[str, Any] | None:
        """加载会话（含 messages 和 meta），不存在返回 None。"""
        fpath = self._find(session_id)
        if not fpath:
            return None
        with open(fpath, encoding="utf-8") as f:
            data = json.load(f)
        return data

    def list_sessions(self, style: str | None = None) -> list[dict[str, Any]]:
        """列出当前用户所有会话摘要（不含 messages）。"""
        result: list[dict[str, Any]] = []
        styles = [style] if style else os.listdir(self._base)
        for st in styles:
            d = self._style_dir(st)
            if not os.path.isdir(d):
                continue
            for fname in os.listdir(d):
                if not fname.endswith(".json"):
                    continue
                if fname == self._AUTOSAVE_NAME:
                    continue  # 滚动自动保存不列入手动会话
                fpath = os.path.join(d, fname)
                try:
                    with open(fpath, encoding="utf-8") as f:
                        data = json.load(f)
                except (json.JSONDecodeError, OSError):
                    continue
                result.append({
                    "id": data.get("id", fname[:-5]),
                    "title": data.get("title", ""),
                    "style": data.get("style", ""),
                    "phase": data.get("phase", "plan"),
                    "created_at": data.get("created_at", ""),
                    "message_count": data.get("message_count", 0),
                })
        result.sort(key=lambda s: s.get("created_at", ""), reverse=True)
        return result

    def delete(self, session_id: str) -> bool:
        """删除会话文件。返回是否成功（autosave 不可经此删除）。"""
        if session_id == "autosave":
            return False
        fpath = self._find(session_id)
        if not fpath:
            return False
        os.remove(fpath)
        # 同时删除导出的 markdown
        mdpath = fpath[:-5] + ".md"
        if os.path.isfile(mdpath):
            os.remove(mdpath)
        return True

    # -----------------------------------------------------------------
    # Autosave（滚动会话：单文件覆盖写，供服务重启自动恢复）
    # -----------------------------------------------------------------

    _AUTOSAVE_NAME = "autosave.json"

    def save_autosave(
        self,
        messages: list[dict[str, Any]],
        style: str,
        phase: str,
        title: str = "",
        compaction: dict[str, Any] | None = None,
        mode: str = "teaching",
    ) -> str:
        """覆盖写当前会话到自动保存文件（每次对话轮次结束调用）。

        返回 autosave 标记（固定 "autosave"）。写盘前按消息条数去重：
        消息未变化时跳过写盘，避免每轮空写。

        mode（2026-09-14）：会话模式随会话恢复 —— 不恢复会让「设成 casual 后重启」
        静默退回 teaching，与「casual 下静默写库」方向相反但同样隐蔽。
        """
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        comp = _serialize_compaction(compaction)
        session = {
            "id": "autosave",
            "title": title.strip()[:100] or "未命名会话",
            "style": style,
            "phase": phase,
            "mode": mode,
            "created_at": ts,
            "message_count": len(messages),
            "messages": self._serialize_messages(messages),
        }
        if comp:
            session["compaction"] = comp
        dirpath = self._style_dir(style)
        fpath = os.path.join(dirpath, self._AUTOSAVE_NAME)
        if os.path.isfile(fpath):
            try:
                with open(fpath, encoding="utf-8") as f:
                    old = json.load(f)
                if old.get("message_count") == len(messages) and old.get("phase") == phase \
                        and old.get("mode", "teaching") == mode \
                        and old.get("compaction") == session.get("compaction"):
                    return "autosave"  # 消息/阶段/模式/压缩状态均无变化，跳过写盘
            except (json.JSONDecodeError, OSError):
                pass
        os.makedirs(dirpath, exist_ok=True)
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump(session, f, ensure_ascii=False, indent=2)
        return "autosave"

    def load_autosave(self, style: str) -> dict[str, Any] | None:
        """读取自动保存的会话；不存在返回 None。"""
        fpath = os.path.join(self._style_dir(style), self._AUTOSAVE_NAME)
        if not os.path.isfile(fpath):
            return None
        try:
            with open(fpath, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return None

    def clear_autosave(self, style: str | None = None) -> None:
        """删除自动保存文件（手动 reset / 会话导入后不再自动复活）。"""
        if style:
            fpath = os.path.join(self._style_dir(style), self._AUTOSAVE_NAME)
            if os.path.isfile(fpath):
                os.remove(fpath)
            return
        for st in os.listdir(self._base):
            fpath = os.path.join(self._style_dir(st), self._AUTOSAVE_NAME)
            if os.path.isfile(fpath):
                os.remove(fpath)

    # -----------------------------------------------------------------
    # Export
    # -----------------------------------------------------------------

    def export_markdown(self, session_id: str) -> str | None:
        """导出会话为 Markdown 格式。返回完整 Markdown 文本，失败返回 None。"""
        session = self.load(session_id)
        if session is None:
            return None
        mdtext = _render_markdown(session)
        mdpath = os.path.join(os.path.dirname(self._find(session_id) or ""), f"{session_id}.md")
        try:
            with open(mdpath, "w", encoding="utf-8") as f:
                f.write(mdtext)
        except OSError:
            pass
        return mdtext

    # -----------------------------------------------------------------
    # Internal
    # -----------------------------------------------------------------

    def _find(self, session_id: str) -> str | None:
        """在当前用户的 sessions 目录下查找会话文件，返回完整路径。"""
        if not os.path.isdir(self._base):
            return None
        for st in os.listdir(self._base):
            fpath = os.path.join(self._style_dir(st), f"{session_id}.json")
            if os.path.isfile(fpath):
                return fpath
        return None

    @staticmethod
    def _serialize_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """序列化消息列表，截断过长内容。

        v2.24：content 可为 str（纯文本）或 list（图文 parts 数组）。列表原样序列化
        （JSON 兼容），仅对 str 做长度截断；避免 str() 破坏多模态结构。
        """
        out: list[dict[str, Any]] = []
        for m in messages:
            entry: dict[str, Any] = {"role": m.get("role", "")}
            content = m.get("content", "")
            entry["content"] = content[:8000] if isinstance(content, str) else content
            if m.get("tool_calls"):
                entry["tool_calls"] = m["tool_calls"]
            if m.get("tool_call_id"):
                entry["tool_call_id"] = m["tool_call_id"]
            # v2.26：思考内容持久化——历史会话回显时可展开查看
            if m.get("reasoning_content"):
                entry["reasoning_content"] = str(m["reasoning_content"])[:20000]
            out.append(entry)
        return out


def _render_markdown(session: dict[str, Any]) -> str:
    """渲染会话为 Markdown 文本（文件后端与 SQLite 后端共用）。"""
    lines: list[str] = []
    lines.append(f"# {session.get('title', '教学对话')}")
    lines.append("")
    lines.append(f"**导师**: {session.get('style', 'luna')}　|　**阶段**: {session.get('phase', 'plan')}　|　**时间**: {session.get('created_at', '')}")
    lines.append("")
    lines.append("---")
    lines.append("")
    for msg in session.get("messages", []):
        role = msg.get("role", "")
        content = content_text(msg.get("content")).strip()
        if not content:
            continue
        if role == "user":
            lines.append("### 👤 学生")
            lines.append("")
            lines.append(content)
            lines.append("")
        elif role == "assistant":
            lines.append(f"### 🤖 {session.get('style', 'AI').capitalize()}")
            lines.append("")
            lines.append(content)
            lines.append("")
        elif role == "tool":
            lines.append(f"> 🔧 工具结果: _{content[:200]}…_" if len(content) > 200 else f"> 🔧 工具结果: {content}")
            lines.append("")
    return "\n".join(lines)


def _load_messages(text: str) -> list[dict[str, Any]]:
    """解析 sessions 表的 messages JSON 列；损坏时返回空列表。"""
    try:
        data = json.loads(text or "[]")
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []


def _parse_compaction(text: str) -> dict[str, Any] | None:
    """解析 sessions 表 compaction JSON 列；缺失/损坏返回 None。"""
    try:
        data = json.loads(text or "")
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


class SqliteSessionBackend(SessionBackend):
    """会话存储的 SQLite 实现（sessions / session_autosave 表，与计量/审计同库）。

    与 SessionManager（文件后端）平行，实现同一 SessionBackend ABC；
    多实例部署 / 团队协作时经 create_session_manager 切换，调用方零改动。
    记录带 user_id 维度（租户化铺垫）；会话量小，message_count 由 messages 列实时计算。
    """

    def __init__(self, agent_root: str, max_per_style: int = 20, user_id: str = "default", db: str = "meter.db"):
        self._db = os.path.join(agent_root, db)
        self._max_per_style = max_per_style
        self.user_id = user_id

    # -----------------------------------------------------------------
    # CRUD
    # -----------------------------------------------------------------

    def save(
        self,
        messages: list[dict[str, Any]],
        style: str,
        phase: str,
        title: str = "",
        compaction: dict[str, Any] | None = None,
    ) -> str:
        """保存当前对话为会话记录，返回 session_id（created_at 带毫秒，同文件后端精度）。"""
        sid = uuid.uuid4().hex[:12]
        ts = time.strftime("%Y-%m-%dT%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
        comp = _serialize_compaction(compaction)
        with closing(open_db(self._db)) as conn:  # 落库失败抛异常，与文件后端 open 失败一致
            conn.execute(
                "INSERT OR REPLACE INTO sessions"
                " (id, user_id, style, title, phase, messages, compaction, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    sid, self.user_id, style,
                    title.strip()[:100] or "未命名会话", phase,
                    json.dumps(self._serialize_messages(messages), ensure_ascii=False),
                    json.dumps(comp, ensure_ascii=False) if comp else "",
                    ts, ts,
                ),
            )
            conn.commit()
        self._trim_style(style)
        return sid

    def _trim_style(self, style: str, max_keep: int | None = None) -> int:
        """删除该 style 下最旧的会话记录（不含 autosave），返回删除数。"""
        limit = max_keep if max_keep is not None else self._max_per_style
        if limit <= 0:
            return 0
        try:
            with closing(open_db(self._db)) as conn:
                cur = conn.execute(
                    "DELETE FROM sessions WHERE style = ? AND user_id = ? AND id NOT IN ("
                    " SELECT id FROM sessions WHERE style = ? AND user_id = ?"
                    " ORDER BY created_at DESC LIMIT ?)",
                    (style, self.user_id, style, self.user_id, limit),
                )
                conn.commit()
                return cur.rowcount
        except sqlite3.Error:
            return 0

    def load(self, session_id: str) -> dict[str, Any] | None:
        """加载会话（含 messages 和 meta），不存在返回 None。"""
        try:
            with closing(open_db(self._db)) as conn:
                row = conn.execute(
                    "SELECT id, title, style, phase, messages, compaction, created_at FROM sessions"
                    " WHERE id = ? AND user_id = ?",
                    (session_id, self.user_id),
                ).fetchone()
        except sqlite3.Error:
            return None
        if not row:
            return None
        messages = _load_messages(row[4])
        result: dict[str, Any] = {
            "id": row[0],
            "title": row[1],
            "style": row[2],
            "phase": row[3],
            "messages": messages,
            "created_at": row[6],
            "message_count": len(messages),
        }
        comp = _parse_compaction(row[5])
        if comp:
            result["compaction"] = comp
        return result

    def list_sessions(self, style: str | None = None) -> list[dict[str, Any]]:
        """列出会话摘要（不含 messages），最新在前。"""
        sql = "SELECT id, title, style, phase, messages, created_at FROM sessions WHERE user_id = ?"
        params: list[Any] = [self.user_id]
        if style:
            sql += " AND style = ?"
            params.append(style)
        sql += " ORDER BY created_at DESC"
        try:
            with closing(open_db(self._db)) as conn:
                rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        return [
            {
                "id": r[0], "title": r[1], "style": r[2], "phase": r[3],
                "message_count": len(_load_messages(r[4])), "created_at": r[5],
            }
            for r in rows
        ]

    def delete(self, session_id: str) -> bool:
        """删除会话记录。返回是否成功（autosave 不可经此删除）。"""
        if session_id == "autosave":
            return False
        try:
            with closing(open_db(self._db)) as conn:
                cur = conn.execute(
                    "DELETE FROM sessions WHERE id = ? AND user_id = ?",
                    (session_id, self.user_id),
                )
                conn.commit()
                return cur.rowcount > 0
        except sqlite3.Error:
            return False

    # -----------------------------------------------------------------
    # Autosave（滚动会话：每导师一条，供服务重启自动恢复）
    # -----------------------------------------------------------------

    def save_autosave(
        self,
        messages: list[dict[str, Any]],
        style: str,
        phase: str,
        title: str = "",
        compaction: dict[str, Any] | None = None,
        mode: str = "teaching",
    ) -> str:
        """覆盖写当前会话到自动保存记录。消息/阶段/模式/压缩状态均无变化时跳过写库。"""
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        comp = _serialize_compaction(compaction)
        comp_json = json.dumps(comp, ensure_ascii=False) if comp else ""
        try:
            with closing(open_db(self._db)) as conn:
                old = conn.execute(
                    "SELECT phase, messages, compaction, mode FROM session_autosave"
                    " WHERE style = ? AND user_id = ?",
                    (style, self.user_id),
                ).fetchone()
                if old and old[0] == phase and len(_load_messages(old[1])) == len(messages) \
                        and (old[2] or "") == comp_json and (old[3] or "teaching") == mode:
                    return "autosave"  # 无变化，跳过写库
                conn.execute(
                    "INSERT OR REPLACE INTO session_autosave"
                    " (style, user_id, phase, mode, title, messages, compaction, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        style, self.user_id, phase, mode,
                        title.strip()[:100] or "未命名会话",
                        json.dumps(self._serialize_messages(messages), ensure_ascii=False),
                        comp_json,
                        ts,
                    ),
                )
                conn.commit()
        except sqlite3.Error:
            pass
        return "autosave"

    def load_autosave(self, style: str) -> dict[str, Any] | None:
        """读取自动保存的会话；不存在返回 None。"""
        try:
            with closing(open_db(self._db)) as conn:
                row = conn.execute(
                    "SELECT style, phase, title, messages, compaction, updated_at, mode"
                    " FROM session_autosave WHERE style = ? AND user_id = ?",
                    (style, self.user_id),
                ).fetchone()
        except sqlite3.Error:
            return None
        if not row:
            return None
        messages = _load_messages(row[3])
        result: dict[str, Any] = {
            "id": "autosave",
            "style": row[0],
            "phase": row[1],
            "title": row[2],
            "messages": messages,
            "created_at": row[5],
            "mode": row[6] or "teaching",
            "message_count": len(messages),
        }
        comp = _parse_compaction(row[4])
        if comp:
            result["compaction"] = comp
        return result

    def clear_autosave(self, style: str | None = None) -> None:
        """删除自动保存记录（全部或指定导师）。"""
        try:
            with closing(open_db(self._db)) as conn:
                if style:
                    conn.execute(
                        "DELETE FROM session_autosave WHERE style = ? AND user_id = ?",
                        (style, self.user_id),
                    )
                else:
                    conn.execute("DELETE FROM session_autosave WHERE user_id = ?", (self.user_id,))
                conn.commit()
        except sqlite3.Error:
            pass

    # -----------------------------------------------------------------
    # Export
    # -----------------------------------------------------------------

    def export_markdown(self, session_id: str) -> str | None:
        """导出会话为 Markdown 文本（数据在库中，无需写 .md 文件）。"""
        session = self.load(session_id)
        if session is None:
            return None
        return _render_markdown(session)

    @staticmethod
    def _serialize_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """复用文件后端的消息序列化规则（截断 8000 字符上限）。"""
        return SessionManager._serialize_messages(messages)


def create_session_manager(agent_root: str, backend: str = "file", **kwargs) -> SessionBackend:
    """按配置选择会话存储后端：file（默认，现有文件实现）/ sqlite（多实例部署）。"""
    if backend == "sqlite":
        return SqliteSessionBackend(agent_root, **kwargs)
    return SessionManager(agent_root, **kwargs)
