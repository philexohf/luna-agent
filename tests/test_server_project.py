"""项目切换回归测试 — /api/project 必须用新路径重建 agent。

事故：_build_agent 误传 old.project_root，切换项目永远不生效
（响应里 project_root 仍是旧根，前端徽章不变）。
"""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.server as server_mod  # noqa: E402


@pytest.fixture()
def fake_agents(tmp_path, monkeypatch):
    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    old_root.mkdir()
    new_root.mkdir()
    fake_old = Mock(project_root=str(old_root), phase="plan", style="luna")
    fake_new = Mock()
    fake_new.project_root = str(new_root)
    fake_new.phase = "plan"
    fake_new.style = "luna"
    fake_new.tools_enabled = True
    fake_new.rag_enabled = False
    fake_new.tools = []
    return str(new_root), fake_old, fake_new


def test_set_project_uses_new_path(tmp_path, monkeypatch, fake_agents):
    new_root, fake_old, fake_new = fake_agents
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake_old)
    captured = {}

    def fake_build(project_root, phase, style, api_key, **kw):
        captured["project_root"] = project_root
        captured["phase"] = phase
        captured["style"] = style
        return fake_new

    monkeypatch.setattr(server_mod, "_build_agent", fake_build)
    req = type("R", (), {})()
    req.path = new_root
    resp = server_mod.set_project(req)
    assert resp["ok"] is True
    assert captured["project_root"] == new_root  # 新路径，不是旧根
    assert resp["project_root"] == new_root
    assert captured["phase"] == "plan"  # 人格/阶段保留


def test_set_project_rejects_missing_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "get_agent", lambda: Mock(project_root="x", phase="plan", style="luna"))
    req = type("R", (), {})()
    req.path = str(tmp_path / "not-exist")
    resp = server_mod.set_project(req)
    assert resp["ok"] is False
    assert "路径不存在" in resp["error"]


def test_chat_history_filters_internal_messages(monkeypatch):
    """/api/history：只返回 user/assistant 可见消息，system/tool 内部消息不外泄。"""
    fake = Mock(style="luna", phase="plan")
    fake.messages = [
        {"role": "system", "content": "内部提示，不外泄"},
        {"role": "user", "content": "学生问题"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t", "function": {"name": "read"}}]},
        {"role": "tool", "content": "工具结果"},
        {"role": "assistant", "content": "导师回答"},
        {"role": "system", "content": "会话恢复提示"},
    ]
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.chat_history()
    assert resp["style"] == "luna"
    assert [(m["role"], m["content"]) for m in resp["messages"]] == [
        ("user", "学生问题"),
        ("assistant", "导师回答"),
    ]


def test_usage_today_delegates(monkeypatch):
    """BUG 修复：/api/usage?today=1 走自然日聚合（午夜归零），不再是滚动 24h 窗口。"""
    fake = Mock()
    fake.usage_today.return_value = {"day": "2026-08-14", "total_tokens": 42}
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.usage_summary(days=7, today=True)
    assert resp["total_tokens"] == 42
    fake.usage_today.assert_called_once()
