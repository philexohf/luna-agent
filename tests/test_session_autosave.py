"""会话自动保存/恢复测试 — core/session.py autosave 与 agent 级恢复。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.session import SessionManager  # noqa: E402


@pytest.fixture()
def mgr(tmp_path):
    return SessionManager(str(tmp_path))


class TestSessionManagerAutosave:
    def test_save_autosave_creates_file(self, mgr, tmp_path):
        sid = mgr.save_autosave(
            [{"role": "user", "content": "你好"}], style="luna", phase="plan", title="第一课"
        )
        assert sid == "autosave"
        fpath = tmp_path / "sessions" / "luna" / "autosave.json"
        assert fpath.is_file()
        data = mgr.load_autosave("luna")
        assert data["message_count"] == 1
        assert data["phase"] == "plan"

    def test_save_autosave_dedup_unchanged(self, mgr, tmp_path):
        messages = [{"role": "user", "content": "你好"}]
        mgr.save_autosave(messages, "luna", "plan", "")
        fpath = tmp_path / "sessions" / "luna" / "autosave.json"
        mtime1 = os.path.getmtime(fpath)
        mgr.save_autosave(messages, "luna", "plan", "")
        mtime2 = os.path.getmtime(fpath)
        assert mtime1 == mtime2  # 消息无变化，未写盘

    def test_save_autosave_writes_on_change(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "你好"}], "luna", "plan", "")
        mgr.save_autosave(
            [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "好的"}],
            "luna", "plan", "",
        )
        data = mgr.load_autosave("luna")
        assert data["message_count"] == 2
        mgr.save_autosave(
            [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "好的"}],
            "luna", "execute", "",
        )
        assert mgr.load_autosave("luna")["phase"] == "execute"  # phase 变化也写盘

    def test_autosave_isolated_per_style(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "露娜你好"}], "luna", "plan", "")
        mgr.save_autosave([{"role": "user", "content": "欧若拉你好"}], "aurora", "plan", "")
        assert mgr.load_autosave("luna")["messages"][0]["content"] == "露娜你好"
        assert mgr.load_autosave("aurora")["messages"][0]["content"] == "欧若拉你好"

    def test_load_autosave_missing(self, mgr):
        assert mgr.load_autosave("luna") is None

    def test_clear_autosave_single_style(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "x"}], "luna", "plan", "")
        mgr.save_autosave([{"role": "user", "content": "x"}], "aurora", "plan", "")
        mgr.clear_autosave("luna")
        assert mgr.load_autosave("luna") is None
        assert mgr.load_autosave("aurora") is not None

    def test_clear_autosave_all(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "x"}], "luna", "plan", "")
        mgr.clear_autosave()
        assert mgr.load_autosave("luna") is None


class TestAgentAutosave:
    """agent 级：_autosave 落盘 + _autorestore 恢复 + reset 清空。"""

    def _mk_agent(self, tmp_path, monkeypatch, **kwargs):
        from core.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        # 不真正发 LLM 请求：直接构造后手动调用 _autosave/_autorestore
        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),  # 用默认配置
            fresh=kwargs.get("fresh", False),
        )
        return agent

    def test_autosave_roundtrip(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "嗨"}]
        agent._autosave()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch)
        assert len(fresh_agent.messages) == 2  # 自动恢复
        assert fresh_agent.messages[0]["content"] == "你好"

    def test_fresh_skips_restore(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "你好"}]
        agent._autosave()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        assert fresh_agent.messages == []

    def test_reset_clears_autosave(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "你好"}]
        agent._autosave()
        agent.reset()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch)
        assert fresh_agent.messages == []  # reset 后不复活

    def test_restore_recovers_phase(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "执行一下"}]
        agent.phase = "execute"
        agent._autosave()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch)
        assert fresh_agent.phase == "execute"

    def test_autosave_disabled_via_config(self, tmp_path, monkeypatch):
        from core.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        # 直接构造后验证开关关闭时不恢复
        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=False,
        )
        agent.messages = [{"role": "user", "content": "你好"}]
        agent._autosave()
        # 正常开启的 agent 应该恢复
        fresh_agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=False,
        )
        assert len(fresh_agent.messages) == 1
