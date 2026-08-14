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
