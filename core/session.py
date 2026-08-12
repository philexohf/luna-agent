"""会话持久化 —— 保存/恢复/导出教学对话。

数据落盘格式:
    sessions/
      <style>/
        <uuid>.json      ← 完整会话（messages + meta）
        <uuid>.md         ← Markdown 导出（按需生成）

用途：
    SessionManager(agent_root).save(messages, style, phase, title) → session_id
    SessionManager(agent_root).load(session_id) → dict（含 messages/meta）
    SessionManager(agent_root).list(style) → [dict, ...]
    SessionManager(agent_root).delete(session_id)
    SessionManager(agent_root).export_markdown(session_id) → str
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

from .storage import SessionBackend


class SessionManager(SessionBackend):
    """教学对话会话的保存/加载/导出管理器。"""

    def __init__(self, agent_root: str, max_per_style: int = 20, user_id: str = "default"):
        self._base = os.path.join(agent_root, "sessions")
        self._max_per_style = max_per_style
        self.user_id = user_id
        os.makedirs(self._base, exist_ok=True)

    # -----------------------------------------------------------------
    # CRUD
    # -----------------------------------------------------------------

    def save(
        self,
        messages: list[dict[str, Any]],
        style: str,
        phase: str,
        title: str = "",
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
        dirpath = os.path.join(self._base, style)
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
        """列出所有会话摘要（不含 messages）。"""
        result: list[dict[str, Any]] = []
        styles = [style] if style else os.listdir(self._base)
        for st in styles:
            d = os.path.join(self._base, st)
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
    ) -> str:
        """覆盖写当前会话到自动保存文件（每次对话轮次结束调用）。

        返回 autosave 标记（固定 "autosave"）。写盘前按消息条数去重：
        消息未变化时跳过写盘，避免每轮空写。
        """
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        session = {
            "id": "autosave",
            "title": title.strip()[:100] or "未命名会话",
            "style": style,
            "phase": phase,
            "created_at": ts,
            "message_count": len(messages),
            "messages": self._serialize_messages(messages),
        }
        dirpath = os.path.join(self._base, style)
        fpath = os.path.join(dirpath, self._AUTOSAVE_NAME)
        if os.path.isfile(fpath):
            try:
                with open(fpath, encoding="utf-8") as f:
                    old = json.load(f)
                if old.get("message_count") == len(messages) and old.get("phase") == phase:
                    return "autosave"  # 消息与阶段均无变化，跳过写盘
            except (json.JSONDecodeError, OSError):
                pass
        os.makedirs(dirpath, exist_ok=True)
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump(session, f, ensure_ascii=False, indent=2)
        return "autosave"

    def load_autosave(self, style: str) -> dict[str, Any] | None:
        """读取自动保存的会话；不存在返回 None。"""
        fpath = os.path.join(self._base, style, self._AUTOSAVE_NAME)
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
            fpath = os.path.join(self._base, style, self._AUTOSAVE_NAME)
            if os.path.isfile(fpath):
                os.remove(fpath)
            return
        for st in os.listdir(self._base):
            fpath = os.path.join(self._base, st, self._AUTOSAVE_NAME)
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
        lines: list[str] = []
        lines.append(f"# {session.get('title', '教学对话')}")
        lines.append("")
        lines.append(f"**导师**: {session.get('style', 'luna')}　|　**阶段**: {session.get('phase', 'plan')}　|　**时间**: {session.get('created_at', '')}")
        lines.append("")
        lines.append("---")
        lines.append("")
        for msg in session.get("messages", []):
            role = msg.get("role", "")
            content = str(msg.get("content") or "").strip()
            if not content:
                continue
            if role == "user":
                lines.append(f"### 👤 学生")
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
        mdpath = os.path.join(os.path.dirname(self._find(session_id) or ""), f"{session_id}.md")
        mdtext = "\n".join(lines)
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
        """在 sessions 目录下查找会话文件，返回完整路径。"""
        for st in os.listdir(self._base):
            d = os.path.join(self._base, st)
            if not os.path.isdir(d):
                continue
            for fname in os.listdir(d):
                if fname == f"{session_id}.json":
                    return os.path.join(d, fname)
        return None

    @staticmethod
    def _serialize_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """序列化消息列表，截断过长内容。"""
        out: list[dict[str, Any]] = []
        for m in messages:
            entry: dict[str, Any] = {"role": m.get("role", "")}
            content = str(m.get("content") or "")
            entry["content"] = content[:8000]  # 单条消息上限
            if m.get("tool_calls"):
                entry["tool_calls"] = m["tool_calls"]
            if m.get("tool_call_id"):
                entry["tool_call_id"] = m["tool_call_id"]
            out.append(entry)
        return out
