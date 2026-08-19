"""SQLite 会话后端测试 — CRUD / 防膨胀 / autosave / 导出 / user_id 隔离 / 工厂。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.session import (
    SessionManager,
    SqliteSessionBackend,
    create_session_manager,
)

MSGS = [
    {"role": "user", "content": "什么是二分查找？"},
    {"role": "assistant", "content": "一种在有序数组中查找的算法。"},
]


def _backend(tmp_path, **kwargs):
    return SqliteSessionBackend(str(tmp_path), **kwargs)


def test_save_load_roundtrip(tmp_path):
    mgr = _backend(tmp_path)
    sid = mgr.save(MSGS, "luna", "plan", title="二分查找")
    data = mgr.load(sid)
    assert data is not None
    assert data["id"] == sid
    assert data["title"] == "二分查找"
    assert data["style"] == "luna"
    assert data["phase"] == "plan"
    assert data["message_count"] == 2
    assert data["messages"][0]["content"] == "什么是二分查找？"


def test_load_missing_returns_none(tmp_path):
    assert _backend(tmp_path).load("nope") is None


def test_list_sessions_summary_and_filter(tmp_path):
    mgr = _backend(tmp_path)
    mgr.save(MSGS, "luna", "plan", title="A")
    mgr.save(MSGS, "luna", "execute", title="B")
    mgr.save(MSGS, "aurora", "plan", title="C")
    all_items = mgr.list_sessions()
    assert len(all_items) == 3
    assert all("messages" not in i for i in all_items)  # 摘要不含消息体
    luna_items = mgr.list_sessions("luna")
    assert len(luna_items) == 2
    # 最新在前（同一毫秒内创建时按插入序倒序仍稳定）
    assert luna_items[0]["created_at"] >= luna_items[1]["created_at"]


def test_trim_style_keeps_newest(tmp_path):
    mgr = _backend(tmp_path, max_per_style=2)
    mgr.save(MSGS, "luna", "plan", title="1")
    mgr.save(MSGS, "luna", "plan", title="2")
    mgr.save(MSGS, "luna", "plan", title="3")
    items = mgr.list_sessions("luna")
    assert len(items) == 2
    assert {i["title"] for i in items} == {"2", "3"}


def test_delete_and_autosave_guard(tmp_path):
    mgr = _backend(tmp_path)
    sid = mgr.save(MSGS, "luna", "plan")
    assert mgr.delete(sid) is True
    assert mgr.load(sid) is None
    assert mgr.delete("autosave") is False  # autosave 不可经 delete 删除


def test_autosave_save_load_skip_clear(tmp_path):
    mgr = _backend(tmp_path)
    assert mgr.load_autosave("luna") is None
    mgr.save_autosave(MSGS, "luna", "plan", title="滚动")
    data = mgr.load_autosave("luna")
    assert data is not None
    assert data["id"] == "autosave"
    assert data["message_count"] == 2
    # 消息与阶段无变化 → 跳过写库（不产生新记录，行为无副作用）
    mgr.save_autosave(MSGS, "luna", "plan", title="滚动")
    mgr.clear_autosave("luna")
    assert mgr.load_autosave("luna") is None


def test_export_markdown(tmp_path):
    mgr = _backend(tmp_path)
    sid = mgr.save(MSGS, "luna", "plan", title="二分查找")
    md = mgr.export_markdown(sid)
    assert md is not None
    assert "二分查找" in md
    assert "什么是二分查找？" in md
    assert mgr.export_markdown("nope") is None


def test_user_id_isolation(tmp_path):
    a = SqliteSessionBackend(str(tmp_path), user_id="u1")
    b = SqliteSessionBackend(str(tmp_path), user_id="u2")
    sid = a.save(MSGS, "luna", "plan")
    assert b.load(sid) is None
    assert b.list_sessions() == []
    # autosave 同样隔离
    a.save_autosave(MSGS, "luna", "plan")
    assert b.load_autosave("luna") is None


def test_factory_selects_backend(tmp_path):
    assert isinstance(create_session_manager(str(tmp_path)), SessionManager)
    assert isinstance(create_session_manager(str(tmp_path), backend="sqlite"), SqliteSessionBackend)
